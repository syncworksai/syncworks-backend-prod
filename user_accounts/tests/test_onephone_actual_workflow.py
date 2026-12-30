"""Actual API endpoints using synthetic isolated users only; no payment paths."""
import json,re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import close_old_connections
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase, APIClient
from user_accounts.models import AuditLog,Business,FavoriteBusiness,Invoice,Notification,ServiceCategory,Ticket,TicketViewEvent
from user_accounts.models.roles import Roles

URL="/api/v1/"
PASSWORD="LocalFixtureOnly123!Aa"


def categories():
    root=ServiceCategory.objects.create(name="Home & Property Services",key="home-property-services",is_active=True)
    hvac=ServiceCategory.objects.create(name="HVAC",key="home-property-services--hvac",parent=root,is_active=True)
    leaf=ServiceCategory.objects.create(name="AC not cooling",key="home-property-services--hvac--ac-not-cooling",parent=hvac,is_active=True)
    plumbing=ServiceCategory.objects.create(name="Plumbing",key="home-property-services--plumbing",parent=root,is_active=True)
    wrong=ServiceCategory.objects.create(name="Fix leaking pipe",key="home-property-services--plumbing--fix-leaking-pipe",parent=plumbing,is_active=True)
    return leaf,wrong


def payload(leaf,email,title="Synthetic AC not cooling"):
    intake={"schema":"syncworks_universal_ticket_intake_v1","contact_preference":"email","customer_email":email,"best_phone":"",
            "concierge_verified_leaf":leaf.key,"concierge_fulfillment_preference":"Mobile visit"}
    return {"category":leaf.pk,"title":title,"service_address":"100 Fictional Pilot Road","service_zip":"36117",
            "is_marketplace":True,"description":"Fictional private thermostat details\nSyncWorks Intake: "+json.dumps(intake)}


def ids(response):
    data=response.data.get("results",[]) if isinstance(response.data,dict) else response.data
    return {row["id"] for row in data}


@override_settings(AUTH_VERIFICATION_BYPASS_EMAILS=[],EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   STRIPE_INVOICE_TEST_CHECKOUT_ENABLED=False)
class OnePhoneActualWorkflowTests(APITestCase):
    def setUp(self):
        self.leaf,self.wrong=categories()
        self.device=APIClient()
        self.accounts={}
    def register(self,name):
        self.device.credentials()
        username="onephone-"+name+"-"+uuid4().hex[:10];email=username+"@example.invalid"
        r=self.device.post(URL+"auth/email/start-verification/",{"email":email,"purpose":"REGISTER"},format="json")
        self.assertEqual(r.status_code,201,r.data)
        self.assertEqual(mail.outbox[-1].to,[email])
        code=re.search(r"(?m)^\d{6}$",mail.outbox[-1].body).group(0)
        r=self.device.post(URL+"auth/email/verify-code/",{"challenge_id":r.data["challenge_id"],"code":code},format="json")
        self.assertEqual(r.status_code,200,r.data)
        r=self.device.post(URL+"auth/register/",{"email":email,"username":username,"first_name":"Fictional","last_name":name,
             "password":PASSWORD,"confirm_password":PASSWORD,"registration_proof":r.data["registration_proof"]},format="json")
        self.assertEqual(r.status_code,201,r.data)
        self.assertTrue(r.data["user"]["email_verified"])
        self.accounts[name]={"email":email,"id":r.data["user"]["id"]}
        self.device.credentials(HTTP_AUTHORIZATION="Token "+r.data["token"])
        return self.accounts[name]
    def login(self,name):
        self.device.credentials()
        r=self.device.post(URL+"auth/login/",{"identifier":self.accounts[name]["email"],"password":PASSWORD},format="json")
        self.assertEqual(r.status_code,200,r.data)
        self.device.credentials(HTTP_AUTHORIZATION="Token "+r.data["token"])
        return r.data["token"]
    def logout(self,token):
        self.assertEqual(self.device.post(URL+"auth/logout/",{},format="json").status_code,200)
        self.device.credentials(HTTP_AUTHORIZATION="Token "+token)
        self.assertIn(self.device.get(URL+"auth/me/").status_code,(401,403))
        self.device.credentials()
    def create_business(self,name,leaf,zip_code):
        self.register(name)
        r=self.device.post(URL+"me/businesses/create/",{"name":"Fictional "+name,"base_zip":zip_code,"services_offered":[leaf.pk],"accepts_marketplace_tickets":True},format="json")
        self.assertEqual(r.status_code,201,r.data)
        bid=r.data["business_id"];self.accounts[name]["business_id"]=bid
        self.assertEqual(self.device.patch(URL+f"businesses/{bid}/",{"business_presence_mode":"on_site","is_online_only":False},format="json").status_code,200)
        r=self.device.patch(URL+f"businesses/{bid}/territory/",{"mode":"ZIP_ONLY","zip_codes":[zip_code]},format="json")
        self.assertEqual(r.status_code,200,r.data)
        return bid
    def scope(self,name):
        return {"HTTP_X_BUSINESS_ID":str(self.accounts[name]["business_id"])}

    def test_one_device_roles_exact_queue_decline_accept_unpaid_invoice(self):
        self.register("customer")
        self.create_business("owner",self.leaf,"36117")
        self.create_business("eligible",self.leaf,"36117")
        self.create_business("wrong_service",self.wrong,"36117")
        self.create_business("wrong_zip",self.leaf,"33101")
        self.register("outsider")
        token=self.login("customer")
        data=payload(self.leaf,self.accounts["customer"]["email"]);key=str(uuid4())
        r=self.device.post(URL+"service-requests/",data,format="json",HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(r.status_code,201,r.data);tid=r.data["ticket_id"];detail=URL+f"tickets/{tid}/"
        again=self.device.post(URL+"service-requests/",data,format="json",HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(again.status_code,200,again.data);self.assertEqual(again.data["ticket_id"],tid)
        changed=self.device.post(URL+"service-requests/",dict(data,title="Changed fixture"),format="json",HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(changed.status_code,409)
        self.assertIn(tid,ids(self.device.get(URL+"tickets/my/")))
        cancelled=self.device.post(URL+"service-requests/",payload(self.leaf,self.accounts["customer"]["email"],"Cancel fixture"),format="json",HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        cid=cancelled.data["ticket_id"]
        r=self.device.post(URL+f"tickets/{cid}/cancel/",{},format="json")
        self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data["status"],"CANCELLED")
        self.logout(token)
        for name in ("wrong_service","wrong_zip"):
            token=self.login(name)
            q=self.device.get(URL+"tickets/marketplace/",**self.scope(name))
            self.assertEqual(q.status_code,200,q.data);self.assertNotIn(tid,ids(q));self.assertNotIn(cid,ids(q))
            self.assertIn(self.device.get(detail,**self.scope(name)).status_code,(403,404))
            self.logout(token)
        token=self.login("outsider")
        self.assertIn(self.device.get(detail).status_code,(403,404));self.logout(token)
        token=self.login("eligible")
        scope=self.scope("eligible");q=self.device.get(URL+"tickets/marketplace/",**scope)
        self.assertEqual(q.status_code,200);self.assertIn(tid,ids(q));self.assertNotIn(cid,ids(q))
        view=self.device.get(detail,**scope);self.assertEqual(view.status_code,200)
        private=json.dumps(view.data)
        self.assertNotIn("Fictional Pilot Road",private);self.assertNotIn(self.accounts["customer"]["email"],private);self.assertNotIn("private thermostat",private)
        decline=self.device.post(detail+"decline_marketplace/",{"reason":"capacity"},format="json",**scope);self.assertEqual(decline.status_code,200,decline.data)
        duplicate=self.device.post(detail+"decline_marketplace/",{"reason":"capacity"},format="json",**scope);self.assertIn(duplicate.status_code,(200,404),duplicate.data)
        if duplicate.status_code==200:self.assertTrue(duplicate.data.get("duplicate"))
        # Live visibility removes a passed opportunity; replay may return 404.
        self.assertNotIn(tid,ids(self.device.get(URL+"tickets/marketplace/",**scope)))
        self.logout(token)
        token=self.login("owner")
        scope=self.scope("owner")
        self.assertIn(tid,ids(self.device.get(URL+"tickets/marketplace/",**scope)))
        r=self.device.post(detail+"accept/",{},format="json",**scope)
        self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data["status"],"ACCEPTED")
        self.assertEqual(self.device.post(detail+"accept/",{},format="json",**scope).status_code,409)
        self.assertNotIn(tid,ids(self.device.get(URL+"tickets/marketplace/",**scope)))
        self.assertIn(tid,ids(self.device.get(URL+"tickets/my/",**scope)))
        self.logout(token)
        token=self.login("customer")
        self.assertEqual(self.device.get(detail).data["status"],"ACCEPTED")
        self.assertEqual(self.device.post(detail+"cancel/",{},format="json").status_code,400)
        self.assertEqual(self.device.post(detail+"start/",{},format="json").status_code,403)
        self.logout(token)
        token=self.login("eligible")
        self.assertIn(self.device.post(detail+"accept/",{},format="json",**self.scope("eligible")).status_code,(403,404,409))
        self.logout(token)
        token=self.login("owner")
        for action,state in (("start","IN_PROGRESS"),("complete","COMPLETED")):
            r=self.device.post(detail+action+"/",{},format="json",**scope);self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data["status"],state)
        r=self.device.post(detail+"create_invoice/",{"title":"Fictional Service Invoice","subtotal":"125.00","tax":"0.00","payment_method":"OTHER"},format="json",**scope)
        self.assertEqual(r.status_code,201,r.data);iid=r.data["id"]
        self.assertEqual(self.device.post(detail+"create_invoice/",{"title":"Duplicate","subtotal":"125.00","tax":"0.00","payment_method":"OTHER"},format="json",**scope).status_code,409)
        r=self.device.post(detail+"send_invoice/",{"invoice_id":iid},format="json",**scope)
        self.assertEqual(r.status_code,200,r.data);self.assertEqual(r.data["status"],"INVOICED")
        self.logout(token)
        token=self.login("customer")
        r=self.device.get(URL+f"invoices/{iid}/");self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data["status"],"SENT");self.assertEqual(r.data["total"],"125.00")
        self.assertEqual(str(r.data["amount_paid"]),"0.00")
        self.assertEqual(self.device.get(detail).data["status"],"INVOICED")
        self.logout(token)
        token=self.login("outsider")
        self.assertIn(self.device.get(URL+f"invoices/{iid}/").status_code,(403,404));self.logout(token)
        row=Invoice.objects.get(pk=iid)
        self.assertEqual(row.status,Invoice.Status.SENT);self.assertEqual(row.amount_paid,0)
        self.assertFalse(row.stripe_checkout_session_id);self.assertFalse(row.stripe_payment_intent_id)
        self.assertFalse(FavoriteBusiness.objects.filter(customer_id=self.accounts["customer"]["id"],business_id=self.accounts["owner"]["business_id"]).exists())
        self.assertEqual(Ticket.objects.filter(pk=tid,assigned_business_id=self.accounts["owner"]["business_id"]).count(),1)
        self.assertEqual(AuditLog.objects.filter(action="marketplace.accepted.v1",metadata__ticket_id=tid).count(),1)
        self.assertEqual(TicketViewEvent.objects.filter(ticket_id=tid,event_type="DECLINED_MARKETPLACE").count(),1)
        self.assertEqual(Notification.objects.filter(recipient_id=self.accounts["customer"]["id"],title="Provider accepted").count(),1)
        print("ONEPHONE_RECEIPT synthetic auth/logout, exact queue redaction, decline duplicate, preaccept cancel, one claim, start, complete, unpaid issued invoice, owner/customer/outsider scope")


@skipUnlessDBFeature("has_select_for_update")
class OnePhoneActualMarketplaceRaceTests(TransactionTestCase):
    def test_two_eligible_owner_claim_first_wins_once(self):
        from user_accounts.services.zip_territory import replace_explicit_territory
        leaf,_=categories();U=get_user_model()
        customer=U.objects.create_user(username="race-"+uuid4().hex,email="race@example.invalid",role=Roles.CUSTOMER)
        ct=Token.objects.create(user=customer)
        accounts=[]
        for i in range(2):
            user=U.objects.create_user(username="race-owner-"+uuid4().hex,role=Roles.SBO)
            b=Business.objects.create(owner=user,name=f"Fictional competitor {i}",base_zip="36117",accepts_marketplace_tickets=True,business_presence_mode=Business.PRESENCE_ON_SITE,service_areas=replace_explicit_territory([],["36117"],"ZIP_ONLY"))
            b.services_offered.add(leaf);tok=Token.objects.create(user=user)
            accounts.append((tok.key,b.pk))
        client=APIClient();client.credentials(HTTP_AUTHORIZATION="Token "+ct.key)
        r=client.post(URL+"service-requests/",payload(leaf,customer.email),format="json",HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual(r.status_code,201,r.data);tid=r.data["ticket_id"];url=URL+f"tickets/{tid}/accept/"
        barrier=Barrier(2)
        def claim(pair):
            close_old_connections()
            try:
                token,bid=pair;c=APIClient();c.credentials(HTTP_AUTHORIZATION="Token "+token)
                barrier.wait(10)
                result=c.post(url,{},format="json",HTTP_X_BUSINESS_ID=str(bid))
                return result.status_code,bid
            finally:close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(claim,accounts[0]);second=pool.submit(claim,accounts[1])
            result=[first.result(timeout=30),second.result(timeout=30)]
        self.assertEqual(sum(code==200 for code,bid in result),1)
        self.assertTrue(all(code in (200,403,404,409) for code,bid in result))
        winner=next(bid for code,bid in result if code==200)
        self.assertEqual(Ticket.objects.get(pk=tid).assigned_business_id,winner)
        self.assertEqual(AuditLog.objects.filter(action="marketplace.accepted.v1",metadata__ticket_id=tid).count(),1)
        self.assertEqual(Notification.objects.filter(recipient=customer,title="Provider accepted").count(),1)
