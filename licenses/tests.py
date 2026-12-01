from django.test import TestCase

# Create your tests here.


from rest_framework.test import APITestCase

from authentication.models import User
from licenses.field_schema import APPROVAL_FLOW_DOC_TYPES, config_doc_type
from licenses.models import ApprovalSettings


class UnifiedLisenziyaApprovalTests(APITestCase):
    def test_single_lisenziya_row(self):
        keys = [k for k, _ in APPROVAL_FLOW_DOC_TYPES]
        self.assertIn("xususi_lisenziya", keys)
        for gone in ("umumi_lisenziya", "istehsal"):
            self.assertNotIn(gone, keys)
        self.assertEqual(dict(APPROVAL_FLOW_DOC_TYPES)["xususi_lisenziya"], "Lisenziya")

    def test_toggle_applies_to_all_lisenziya_types(self):
        admin = User.objects.create_user("adm", "a@x.az", "pw", is_staff=True)
        self.client.force_authenticate(admin)
        r = self.client.patch("/api/licenses/approval-settings/",
                              {"doc_type": "xususi_lisenziya", "staged_approval_enabled": False}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        for dt in ("xususi_lisenziya", "umumi_lisenziya", "istehsal"):
            self.assertFalse(ApprovalSettings.get_for(dt).staged_approval_enabled, dt)
        self.assertEqual(config_doc_type("ixrac"), "ixrac")
        rows = self.client.get("/api/licenses/approval-settings/").json()
        self.assertEqual([x["label"] for x in rows if x["doc_type"].endswith("lisenziya")], ["Lisenziya"])


class DisabledApprovalCertificateTests(APITestCase):
    def test_active_doc_gets_certificate_when_flow_disabled(self):
        from licenses.models import LicenseCertificate, PermitDocument
        from organizations.models import Organization
        ApprovalSettings.get_for("xususi_lisenziya")
        s = ApprovalSettings.get_for("umumi_lisenziya"); s.staged_approval_enabled = False; s.save()
        org = Organization.objects.create(full_name="O", voen="1000000009")
        doc = PermitDocument.objects.create(doc_type="umumi_lisenziya", organization=org, status="aktiv")
        self.assertTrue(LicenseCertificate.objects.filter(permit_document=doc).exists())
        LicenseCertificate.objects.all().delete()
        admin = User.objects.create_user("adm2", "a2@x.az", "pw", is_staff=True)
        self.client.force_authenticate(admin)
        r = self.client.get(f"/api/licenses/permit-documents/{doc.pk}/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["certificate_id"])


class IssueDateTests(APITestCase):
    def test_issue_date_set_when_active(self):
        from licenses.models import PermitDocument
        from organizations.models import Organization
        org = Organization.objects.create(full_name="O2", voen="1000000010")
        d = PermitDocument.objects.create(doc_type="xususi_lisenziya", organization=org, status="gozleyir")
        self.assertIsNone(d.issue_date)
        d.status = "aktiv"; d.save()
        d.refresh_from_db()
        self.assertIsNotNone(d.issue_date)


class LegacyImportModeTests(APITestCase):
    def _create(self):
        from organizations.models import Organization
        org, _ = Organization.objects.get_or_create(voen="1000000077", defaults={"full_name": "Legacy Org"})
        admin, _ = User.objects.get_or_create(username="legacy", defaults={"email": "l@x.az", "is_staff": True, "organization": org})
        self.client.force_authenticate(admin)
        return self.client.post("/api/licenses/permit-documents/", {
            "doc_type": "xususi_lisenziya", "organization": org.id, "submission_mode": "file",
            "applicant_name": "Legacy Org", "voen": "1000000077",
            "form_data": {"lisenziya_nomresi": "L-001", "mehsulun_novu": "X", "lisenziya_tipi": "t", "fealiyyet_sahesi": "herbi_texnika",
                          "istinad_maddesi_bendleri": ["a"]},
        }, format="json")

    def test_active_without_documents_in_legacy_mode(self):
        from django.test import override_settings
        with override_settings(LEGACY_LICENSE_IMPORT_MODE=True):
            r = self._create()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["status"], "aktiv")
        self.assertTrue(r.json()["certificate_id"])
        self.assertTrue(r.json()["issue_date"])
        self.assertEqual(r.json()["number"], "L-001")  # sənəd nömrəsi = əl ilə yazılan lisenziya nömrəsi

    def test_manual_number_required_and_unique(self):
        r = self._create()
        self.assertEqual(r.status_code, 201, r.content)
        r2 = self._create()  # eyni nömrə
        self.assertEqual(r2.status_code, 400)

    def test_draft_when_mode_off(self):
        from django.test import override_settings
        with override_settings(LEGACY_LICENSE_IMPORT_MODE=False):
            r = self._create()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["status"], "qaralama")


class SignerSelectionTests(TestCase):
    def setUp(self):
        from authentication.models import User
        from rest_framework.test import APIClient
        self.admin = User.objects.create_user(username="adm", email="a1@x.az", password="x", is_staff=True, is_superuser=True)
        self.lead = User.objects.create_user(username="lead", email="a2@x.az", password="x", first_name="Hidayət", last_name="Əzimov", can_sign=True)
        self.other = User.objects.create_user(username="oth", email="a3@x.az", password="x")
        self.client = APIClient()
        self.client.force_authenticate(self.admin)

    def test_candidates_endpoint_only_can_sign(self):
        r = self.client.get("/api/licenses/signer-candidates/")
        self.assertEqual(r.status_code, 200)
        ids = [x["id"] for x in r.json()]
        self.assertIn(self.lead.id, ids)
        self.assertNotIn(self.other.id, ids)

    def test_signer_validation(self):
        from licenses.serializers import PermitDocumentCreateSerializer
        f = PermitDocumentCreateSerializer().fields["signer"]
        self.assertEqual(f.run_validation(self.lead.id), self.lead)
        with self.assertRaises(Exception):
            PermitDocumentCreateSerializer().validate_signer(self.other)


class CertificateTitleTests(TestCase):
    def test_title_by_type(self):
        from types import SimpleNamespace
        from licenses.certificate_pdf import _certificate_title
        d = lambda t, disp="Ixrac": SimpleNamespace(doc_type=t, get_doc_type_display=lambda: disp)
        self.assertEqual(_certificate_title(d("umumi_lisenziya")), "ÜMUMİ LİSENZİYA")
        self.assertEqual(_certificate_title(d("xususi_lisenziya")), "XÜSUSİ LİSENZİYA")
        self.assertEqual(_certificate_title(d("idxal", "İdxal")), "İDXAL")


class BendSentenceTests(TestCase):
    def test_sentence(self):
        from licenses.certificate_pdf import _bend_sentence
        self.assertEqual(
            _bend_sentence(["bend_texnika_1", "bend_texnika_2", "bend_texnika_3", "bend_texnika_4"]),
            "Döyüş təyinatlı hərbi texnikanın layihələndirilməsi, istehsalı, sınaqdan keçirilməsi, quraşdırılması, "
            "montajı, təmiri, texniki xidmət göstərilməsi və saxlanılmasını",
        )
        self.assertEqual(_bend_sentence(["bend_silah_4"]), "Döyüş təyinatlı hərbi silahın saxlanılmasını")
        self.assertEqual(_bend_sentence([]), "")


class BendCategoryTests(TestCase):
    def test_category_by_activity(self):
        from licenses.field_schema import compute_lisenziya_kateqoriya as c
        all_texnika = [f"bend_texnika_{n}" for n in range(1, 6)]
        self.assertEqual(c(all_texnika, "herbi_texnika"), "umumi_lisenziya")
        self.assertEqual(c(all_texnika[:1], "herbi_texnika"), "xususi_lisenziya")
        self.assertEqual(c(all_texnika[:3], "herbi_texnika"), "xususi_lisenziya")
        self.assertEqual(c(all_texnika, "silah"), "xususi_lisenziya")  # yanlış sahənin bəndləri sayılmır
        self.assertEqual(c([f"bend_silah_{n}" for n in range(1, 6)], "silah"), "umumi_lisenziya")

    def test_save_drops_foreign_bends(self):
        from licenses.models import PermitDocument
        d = PermitDocument(doc_type="xususi_lisenziya", form_data={
            "fealiyyet_sahesi": "silah",
            "istinad_maddesi_bendleri": [f"bend_silah_{n}" for n in range(1, 6)] + ["bend_texnika_1"],
        })
        d.save()
        self.assertEqual(d.doc_type, "umumi_lisenziya")
        self.assertNotIn("bend_texnika_1", d.form_data["istinad_maddesi_bendleri"])


class ThreeStageFlowTests(TestCase):
    """Yoxlama (operator) -> Təsdiq (təsdiq hüququ) -> İmzalama (imza hüququ) -> aktiv."""

    def setUp(self):
        from authentication.models import User
        from organizations.models import Organization
        from rest_framework.test import APIClient
        from workflow.models import ApproverPermission, MsnOperator
        self.APIClient = APIClient
        self.org = Organization.objects.create(full_name="Org", voen="1000000077")
        self.root = User.objects.create_user("root", "r@x.az", "x", is_staff=True, is_superuser=True)
        self.op1 = User.objects.create_user("op1", "o1@x.az", "x")
        self.op2 = User.objects.create_user("op2", "o2@x.az", "x")
        MsnOperator.objects.create(user=self.op1)
        MsnOperator.objects.create(user=self.op2)
        self.approver = User.objects.create_user("apr", "ap@x.az", "x")
        ApproverPermission.objects.create(user=self.approver, doc_type="xususi_lisenziya", can_approve=True)
        self.signer = User.objects.create_user("sig", "s@x.az", "x", can_sign=True)
        self.nobody = User.objects.create_user("nob", "n@x.az", "x")

    def _doc(self, creator, status="yoxlamada", stage=1):
        from licenses.models import PermitDocument
        return PermitDocument.objects.create(doc_type="xususi_lisenziya", organization=self.org, status=status,
                                             approval_stage=stage, created_by=creator, applicant_name="X")

    def _client(self, user):
        c = self.APIClient()
        c.force_authenticate(user)
        return c

    def test_full_flow(self):
        doc = self._doc(self.op1)
        r = self._client(self.op1).post(f"/api/licenses/permit-documents/{doc.id}/operator-review/",
                                        {"decision": "ugurlu"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        doc.refresh_from_db()
        self.assertEqual((doc.status, doc.approval_stage), ("gozleyir", 2))
        # Təsdiq: yalnız təsdiq hüququ olan
        self.assertIn(self._client(self.nobody).post(f"/api/licenses/permit-documents/{doc.id}/approve/").status_code, (403, 404))
        self.assertEqual(self._client(self.signer).post(f"/api/licenses/permit-documents/{doc.id}/approve/").status_code, 403)
        self.assertEqual(self._client(self.approver).post(f"/api/licenses/permit-documents/{doc.id}/approve/").status_code, 200)
        doc.refresh_from_db()
        self.assertEqual(doc.approval_stage, 3)
        # İmzalama: yalnız imza hüququ olan
        self.assertEqual(self._client(self.approver).post(f"/api/licenses/permit-documents/{doc.id}/approve/").status_code, 403)
        self.assertEqual(self._client(self.signer).post(f"/api/licenses/permit-documents/{doc.id}/approve/").status_code, 200)
        doc.refresh_from_db()
        self.assertEqual(doc.status, "aktiv")
        self.assertTrue(hasattr(doc, "certificate"))

    def test_operator_sees_only_own_documents(self):
        d1, d2 = self._doc(self.op1), self._doc(self.op2)
        from workflow.operators import pending_for_operator
        self.assertEqual(set(pending_for_operator(self.op1).values_list("id", flat=True)), {d1.id})
        self.assertEqual(set(pending_for_operator(self.op2).values_list("id", flat=True)), {d2.id})
        r = self._client(self.op2).post(f"/api/licenses/permit-documents/{d1.id}/operator-review/",
                                        {"decision": "ugurlu"}, format="json")
        self.assertEqual(r.status_code, 404)

    def test_reject_and_work_status(self):
        from workflow.operators import work_status
        doc = self._doc(self.op1)
        self.assertEqual(work_status(doc), "icra_olunur")
        r = self._client(self.op1).post(f"/api/licenses/permit-documents/{doc.id}/operator-review/",
                                        {"decision": "imtina", "comment": "sehv"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        doc.refresh_from_db()
        self.assertEqual((doc.status, work_status(doc)), ("legv", "imtina"))
        rows = self._client(self.root).get("/api/workflow/operators/").json()["results"]
        row = [x for x in rows if x["user_id"] == self.op1.id][0]
        self.assertEqual(row["works_rejected"], 1)

    def test_on_leave_signer_cannot_be_selected(self):
        from licenses.serializers import PermitDocumentCreateSerializer
        self.signer.on_leave = True
        self.signer.save()
        with self.assertRaises(Exception):
            PermitDocumentCreateSerializer().validate_signer(self.signer)


class DesignatedApproverTests(ThreeStageFlowTests):
    def test_designated_approver_and_leave(self):
        from workflow.models import ApproverPermission, DocumentWorkflowConfig
        other = self.nobody
        ApproverPermission.objects.create(user=other, doc_type="xususi_lisenziya", can_approve=True)
        DocumentWorkflowConfig.objects.create(doc_type="xususi_lisenziya", stage2_user=self.approver)
        doc = self._doc(self.op1, status="gozleyir", stage=2)
        from licenses.views import _user_can_approve_document as can
        self.assertTrue(can(self.approver, doc))
        self.assertFalse(can(other, doc))          # seçilmiş şəxs var - yalnız o
        self.approver.on_leave = True
        self.approver.save()
        self.assertTrue(can(other, doc))           # seçilmiş şəxs məzuniyyətdə - hüququ olan hamı
        self.assertFalse(can(self.approver, doc))


class HistoryTests(ThreeStageFlowTests):
    def test_document_history_and_activity_log(self):
        doc = self._doc(self.op1)
        self._client(self.op1).post(f"/api/licenses/permit-documents/{doc.id}/operator-review/", {"decision": "ugurlu"}, format="json")
        self._client(self.approver).post(f"/api/licenses/permit-documents/{doc.id}/approve/")
        r = self._client(self.root).get(f"/api/licenses/permit-documents/{doc.id}/history/")
        self.assertEqual(r.status_code, 200, r.content)
        labels = [e["label"] for e in r.json()["results"]]
        self.assertIn("Sənəd yaradıldı", labels)
        self.assertIn("Yoxlama: uğurlu", labels)
        self.assertIn("Təsdiq edildi", labels)

        # Hərəkət tarixçəsi: yalnız operator yox, adi istifadəçinin (təsdiq edən) əməliyyatı da yazılır
        from audit.models import OperatorActivity
        self.assertTrue(OperatorActivity.objects.filter(operator=self.approver, action="permit.approve").exists())
        rows = self._client(self.root).get("/api/audit/history/?only_changes=1").json()
        self.assertGreaterEqual(rows["total"], 2)
        self.assertEqual(self._client(self.approver).get("/api/audit/history/").status_code, 403)
