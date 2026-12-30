from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from platform_growth.models import (
    GrowthAutomationRecipe,
    GrowthChannelConnection,
    GrowthContentDraft,
    GrowthContentQueueItem,
    GrowthOAuthToken,
    GrowthScheduledPostJob,
)
from platform_growth.services.posting import PublishResult, SocialPublishError, publish_instagram_image_post
from platform_growth.services.runtime import (
    prepare_due_scheduled_posts,
    publish_ready_scheduled_posts,
    run_recipe,
)


@pytest.fixture(autouse=True)
def isolate_growth_runtime_rows():
    GrowthScheduledPostJob.objects.all().delete()
    GrowthContentQueueItem.objects.all().delete()
    GrowthOAuthToken.objects.all().delete()
    GrowthContentDraft.objects.all().delete()
    GrowthChannelConnection.objects.all().delete()
    GrowthAutomationRecipe.objects.all().delete()
    yield
    GrowthScheduledPostJob.objects.all().delete()
    GrowthContentQueueItem.objects.all().delete()
    GrowthOAuthToken.objects.all().delete()
    GrowthContentDraft.objects.all().delete()
    GrowthChannelConnection.objects.all().delete()
    GrowthAutomationRecipe.objects.all().delete()


@pytest.mark.django_db
def test_content_calendar_bot_creates_draft_without_sending():
    recipe = GrowthAutomationRecipe.objects.create(
        name="Content Calendar Bot",
        trigger_type="SCHEDULED",
        recipe={
            "bot_key": "content_calendar",
            "schedule": {"interval_minutes": 60},
            "target_platform": "instagram",
            "template": {
                "title": "Tip",
                "body": "Helpful business tip.",
                "media_url": "https://cdn.example.com/tip.jpg",
            },
        },
    )
    result = run_recipe(recipe, force=True)
    assert result.status == "COMPLETED"
    assert result.data["outbound_sent"] is False
    draft = GrowthContentDraft.objects.get(id=result.data["draft_id"])
    assert draft.status == GrowthContentDraft.Status.DRAFT
    assert draft.metadata["requires_approval"] is True
    assert draft.metadata["target_platform"] == "instagram"
    assert draft.metadata["media_url"] == "https://cdn.example.com/tip.jpg"


@pytest.mark.django_db
def test_legacy_ready_and_pending_are_never_external_approval():
    connection=GrowthChannelConnection.objects.create(provider="META",external_account_id="legacy",status="CONNECTED")
    draft=GrowthContentDraft.objects.create(title="Legacy approved",body="No sealed permission",status="APPROVED")
    item=GrowthContentQueueItem.objects.create(draft=draft,channel_connection=connection,status="SCHEDULED")
    for status in ("PENDING","READY"):
        GrowthScheduledPostJob.objects.create(queue_item=item,run_at=timezone.now()-timedelta(minutes=1),status=status)
    with patch.dict("os.environ",{"GROWTH_FOUNDER_PUBLISH_ENABLED":"true"}),patch("platform_growth.services.founder_social_adapter.dispatch") as provider:
        assert prepare_due_scheduled_posts()["ready"]==0
        assert publish_ready_scheduled_posts()["published"]==0
        provider.assert_not_called()
    assert GrowthScheduledPostJob.objects.filter(status="READY").count()==1
    assert GrowthContentQueueItem.objects.get(pk=item.pk).status=="SCHEDULED"


@pytest.mark.django_db
def test_instagram_adapter_creates_container_then_publishes():
    connection = GrowthChannelConnection.objects.create(provider=GrowthChannelConnection.Provider.META, external_account_id="runtime-page-ig-adapter", status=GrowthChannelConnection.Status.CONNECTED, metadata={"account_kind": "facebook_page", "selected_account": {"instagram_business_account": {"id": "ig-123"}}})
    GrowthOAuthToken.objects.create(connection=connection, provider="META", access_token="secret-token", is_active=True)

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload
            self.ok = True
        def json(self):
            return self.payload

    with patch("platform_growth.services.posting.requests.post", side_effect=[FakeResponse({"id": "container-1"}), FakeResponse({"id": "media-1"})]) as post:
        result = publish_instagram_image_post(connection=connection, message="Caption", media_url="https://cdn.example.com/image.jpg")
    assert result.provider == "INSTAGRAM"
    assert result.external_post_id == "media-1"
    assert post.call_count == 2
    assert post.call_args_list[0].args[0].endswith("/ig-123/media")
    assert post.call_args_list[1].args[0].endswith("/ig-123/media_publish")


@pytest.mark.django_db
def test_instagram_requires_public_https_media():
    connection = GrowthChannelConnection.objects.create(provider=GrowthChannelConnection.Provider.META, external_account_id="runtime-page-ig-bad", status=GrowthChannelConnection.Status.CONNECTED, metadata={"account_kind": "facebook_page", "selected_account": {"instagram_business_account": {"id": "ig-bad"}}})
    GrowthOAuthToken.objects.create(connection=connection, provider="META", access_token="secret-token", is_active=True)
    with pytest.raises(SocialPublishError, match="public HTTPS"):
        publish_instagram_image_post(connection=connection, message="Caption", media_url="http://local/image.jpg")


