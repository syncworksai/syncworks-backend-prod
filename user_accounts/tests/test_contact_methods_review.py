"""Pure future contact contract tests only; no DB or messaging."""
from django.test import SimpleTestCase
from user_accounts.services.contact_methods_review import ContactAccessEvidence,ContactReviewError,VERSION,reviewed_contact,project_reviewed_contact


def payload(methods=None,**fields):
    return {"version":VERSION,"contact_methods":methods or ["email","call"],"share_selected_contacts":True,**fields}


class ReviewedContactMethodsTests(SimpleTestCase):
    def test_email_and_call_are_distinct_selected_channels(self):
        result=reviewed_contact(payload(["call","email"],contact_email="customer@example.invalid",contact_phone="+12025550123"))
        self.assertEqual(result["contact_methods"],["email","call"])
        self.assertEqual(result["contact_email"],"customer@example.invalid")
        self.assertEqual(result["contact_phone"],"+12025550123")

    def test_email_only_has_no_phone_and_phone_only_has_no_email(self):
        email=reviewed_contact(payload(["email"],contact_email="customer@example.invalid"))
        self.assertNotIn("contact_phone",email)
        phone=reviewed_contact(payload(["text","call"],contact_phone="+12025550123"))
        self.assertEqual(phone["contact_methods"],["call","text"])
        self.assertNotIn("contact_email",phone)

    def test_reject_unselected_extra_or_missing_contact_and_nonliteral_consent(self):
        bad=[payload(["email"],contact_email="customer@example.invalid",contact_phone="+12025550123"),
             payload(["text"],contact_phone="+12025550123",contact_email="customer@example.invalid"),
             payload(["email","text"],contact_email="customer@example.invalid"),
             payload(["call"]),payload(["email"],contact_email="not email"),
             payload(["text"],contact_phone="2025550123"),
             payload(["call"],contact_phone="+12025550123",medical_reason="do not collect"),
             payload(["email"],contact_email="customer@example.invalid",share_selected_contacts=1),
             payload(["either"],contact_phone="+12025550123"),
             dict(payload(["email"],contact_email="customer@example.invalid"),contact_methods=[]),
             payload(["email","email"],contact_email="customer@example.invalid"),
             payload(["email"],contact_email="customer@example.invalid",version="legacy")]
        for item in bad:
            with self.assertRaises(ContactReviewError):reviewed_contact(item)

    def test_only_own_or_exact_accepted_authorized_business_projection(self):
        value=payload(contact_email="customer@example.invalid",contact_phone="+12025550123")
        own=ContactAccessEvidence(1,1,True)
        qualified=ContactAccessEvidence(2,1,True,7,7,True,True,scope="BUSINESS")
        for e in (own,qualified):
            result=project_reviewed_contact(value,e)
            self.assertEqual(result["contact_methods"],["email","call"])
            self.assertFalse(result["contacts_verified"])
            self.assertFalse(result["automatic_contact_authorized"])
        wrong=(ContactAccessEvidence(2,1,True,7,8,True,True,scope="BUSINESS"),
               ContactAccessEvidence(2,1,True,7,7,False,True,scope="BUSINESS"),
               ContactAccessEvidence(2,1,True,7,7,True,False,scope="BUSINESS"),
               ContactAccessEvidence(2,1,False,7,7,True,True,scope="BUSINESS"),
               ContactAccessEvidence(1,1,False),
               ContactAccessEvidence(2,1,True,None,None,True,True,scope="BUSINESS"),
               ContactAccessEvidence(True,1,True),ContactAccessEvidence(1,1,True,7,8,True,True,scope="BUSINESS"),ContactAccessEvidence(2,1,True,7,7,True,True,scope="UNKNOWN"),None)
        for e in wrong:self.assertIsNone(project_reviewed_contact(value,e))

    def test_legacy_or_invalid_receipt_never_infers_from_account(self):
        own=ContactAccessEvidence(1,1,True)
        # v1 either means call/text, not email+phone, and no reviewed v2 record.
        self.assertIsNone(project_reviewed_contact({"contact_preference":"either","customer_email":"customer@example.invalid","best_phone":"+12025550123"},own))
        self.assertIsNone(project_reviewed_contact(payload(["email"],contact_email="customer@example.invalid",customer_phone="hidden"),own))
