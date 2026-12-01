from datetime import timedelta

from django.db import models
from django.db.models import Count
from django.db.models.functions import TruncDate, TruncMonth, TruncYear
from django.http import HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from organizations.models import AuthorizedPerson
from organizations.permissions import scoped_organization_ids

from licenses.certificate_pdf import build_certificate_pdf
from licenses.field_schema import (
    APPROVAL_FLOW_DOC_TYPES, APPROVAL_LISENZIYA_TYPES, DOC_TYPES, config_doc_type, get_schema,
)
from licenses.anket_docx import build_anket_template, parse_anket_template
from licenses.models import ApprovalSettings, LicenseCertificate, PermitDocument, PermitDocumentFile
from licenses.serializers import (
    ApprovalSettingsSerializer,
    LicenseCertificateSerializer,
    PermitDocumentCreateSerializer,
    PermitDocumentDetailSerializer,
    PermitDocumentListSerializer,
    SignCertificateSerializer,
)
from workflow.models import ApproverPermission, DocumentWorkflowConfig
from workflow.notify import (
    notify_certificate_ready,
    notify_certificate_signed,
    notify_stage2_reviewer,
    notify_stage3_signers,
)
from licenses.submission import missing_required_files, submit_if_complete
from workflow.operators import (
    is_main_admin, is_operator, pending_for_operator, review_document,
)






FILE_FIELD_PREFIX = "file__"

DOC_TYPES_PAYLOAD = [{"key": key, "label": label} for key, label in DOC_TYPES]
_GRANULARITY_TRUNC = {"day": TruncDate, "month": TruncMonth, "year": TruncYear}

# doc_type (licenses.field_schema.DOC_TYPES açarı) -> permissions_module.Module.key.
# İxrac və idxal eyni "idxal-ixrac" modulunun altındadır (bax seed_modules_shell.py).
DOC_TYPE_MODULE_KEY = {
    "ixrac": "idxal-ixrac",
    "idxal": "idxal-ixrac",
    # "İstehsal" bundan sonra "Lisenziya" adı altında Xüsusi/Ümumi olaraq
    # bölünüb, amma hər ikisi eyni "lisenziya" icazə modulunun altındadır.
    "istehsal": "lisenziya",
    "xususi_lisenziya": "lisenziya",
    "umumi_lisenziya": "lisenziya",
    "xususi_satis": "xususi-satis",
    "edv_guzest": "edv-guzesti",
}


def _can_create_doc_type(user, doc_type: str) -> bool:
    """İstifadəçinin bu sənəd növü üçün 'Yaratma' (can_create) icazəsi olub-olmadığını yoxlayır.
    Tam admin/qurum admini/istənilən mərhələdə təsdiq hüququ olanlar üçün məhdudiyyət yoxdur -
    bu, yalnız 'İcazələr'də konkret modul üzrə açıq şəkildə can_create verilmiş adi işçilər
    üçün əlavə maneədir (bax permissions_module - "hansı modulda create edə bilər")."""
    if user.is_superuser or user.is_staff or getattr(user, "is_org_admin", False):
        return True
    from permissions_module.models import Module, has_module_permission

    module_key = DOC_TYPE_MODULE_KEY.get(doc_type)
    if not module_key:
        return True
    module = Module.objects.filter(key=module_key).first()
    if not module:
        return True
    return has_module_permission(user, module.id, "create")


def _user_can_approve_document(user, document, config=None) -> bool:
    """Konkret sənədin hazırkı mərhələsini bu istifadəçi təsdiqləyə/rədd edə bilərmi?

    3 mərhələ (qurum təsdiqi yoxdur):
      - 1 Yoxlama  : operator (bax workflow.operators.review_document) - bu funksiya YOX.
      - 2 Təsdiq   : həmin sənəd növü üzrə təsdiq hüququ (ApproverPermission) olan istifadəçilər.
      - 3 İmzalama : imza hüququ (can_sign) olan MSN istifadəçiləri (məzuniyyətdə olmayan).
    Baş admin (superuser) hər mərhələni edə bilər.
    """
    if user.is_superuser:
        return True
    from workflow.notify import approver_users, signer_users
    if document.approval_stage == 2:
        return any(u.id == user.id for u in approver_users(document))
    if document.approval_stage == 3:
        return any(u.id == user.id for u in signer_users(document))
    return False


def _user_is_any_approver(user) -> bool:
    """Sənədlərin siyahısını (bütün təşkilatlar üzrə) görməli olan istifadəçidirmi:
    təsdiq hüququ və ya imza hüququ olan istifadəçi."""
    if user.is_superuser or user.is_staff:
        return True
    return bool(user.can_sign) or ApproverPermission.objects.filter(user=user, can_approve=True).exists()


class LicenseCertificateView(viewsets.ReadOnlyModelViewSet):
    """Lisenziya tam təsdiqləndikdən (2-ci mərhələ) sonra avtomatik yaranan rəsmi sənəd qeydi.
    Görüntü hazırda generic-dir (bax LicenseCertificateSerializer.schema) - real vizual şablon
    təqdim ediləndə buradan render ediləcək.

    GET  /api/licenses/certificates/            - cari istifadəçinin görə bildiyi sənədlər
    GET  /api/licenses/certificates/<id>/        - tək sənəd (schema + form_data ilə)
    POST /api/licenses/certificates/<id>/complete/ - 'Tamamlandı' düyməsi. Sənəd bunsuz da
         yaradılıb (bax PermitDocument.approve_stage) - bu, sadəcə istifadəçinin sənədi
         nəzərdən keçirib təsdiqlədiyini qeyd edir, LicenseCertificate-i YENİDƏN YARATMIR.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = LicenseCertificateSerializer
    queryset = LicenseCertificate.objects.select_related("permit_document", "permit_document__organization")

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        # Superuser / staff -> bütün sertifikatlar
        if user.is_superuser or user.is_staff:
            return qs

        # Approver -> bütün sertifikatlar
        if _user_is_any_approver(user):
            return qs

        # 'Sənədlərim' - qurum admini olub-olmamasından asılı olmayaraq HƏR İSTİFADƏÇİ yalnız
        # ÖZ yaratdığı sənədlərdən yaranan sertifikatları görür (təşkilatın digər sənədləri
        # üçün bax PermitDocumentViewSet - lisenziya/idxal-ixrac/xüsusi-satış/ƏDV-güzəşt
        # siyahıları təşkilat üzrə geniş əhatəlidir, amma 'Sənədlərim' fərqli, şəxsi bir görünüşdür).
        return qs.filter(permit_document__created_by=user)

    @action(detail=True, methods=["post"])
    def complete(self, request, pk=None):
        certificate = self.get_object()
        if certificate.status != "tamamlandi":
            certificate.mark_completed(request.user)
        return Response(LicenseCertificateSerializer(certificate).data)

    @action(detail=True, methods=["get"])
    def pdf(self, request, pk=None):
        """Sənədi PDF formatında qaytarır (bax licenses.certificate_pdf).
        ?download=1 versə 'Content-Disposition: attachment', əks halda brauzerdə (iframe)
        birbaşa göstərilə bilən 'inline' cavab qaytarılır."""
        certificate = self.get_object()
        pdf_bytes = build_certificate_pdf(certificate)

        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        disposition = "attachment" if request.query_params.get("download") else "inline"
        response["Content-Disposition"] = f'{disposition}; filename="{certificate.number}.pdf"'
        return response

    @action(detail=True, methods=["post"])
    def sign(self, request, pk=None):
        """Sənədi SİM İmza / Asan İmza ilə imzalayır.

        !!! MOCK - real şlüz inteqrasiya EDİLMƏYİB !!! Hazırda yalnız telefon nömrəsini
        doğrulayıb sənədi imzalanmış kimi işarələyir. Real inteqrasiya üçün lazımdır:
          - SİM İmza: mobil operatorun (Azercell/Bakcell/Nar) SOAP/REST şlüzü, təşkilat
            üçün əldə edilmiş API təsdiqi/sertifikat.
          - Asan İmza: DTX-in Asan İmza API-si (https://asanimza.az), müraciət olunmuş
            inteqrasiya sazişi + client sertifikatı.
        Hər iki halda əsl axın asinxrondur (istifadəçi telefonunda PIN təsdiqləyir, bu
        müddətdə status 'pending' olur, sonra webhook/polling ilə yekunlaşır) - bu action
        hazırda həmin gözləmə addımını simulyasiya etmədən birbaşa uğurlu nəticə qaytarır.
        """
        certificate = self.get_object()
        serializer = SignCertificateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        from django.utils import timezone
        certificate.is_signed = True
        certificate.signature_method = data["method"]
        certificate.signed_phone = data["phone"]
        certificate.signed_at = timezone.now()
        certificate.save(update_fields=["is_signed", "signature_method", "signed_phone", "signed_at"])

        # "Verilmə tarixi" istifadəçi tərəfindən doldurulmur - lisenziya YALNIZ
        # imzalandıqdan sonra rəsmi "verilmiş" sayılır, ona görə tarix də məhz
        # bu anda (ilk imza anında) sənədə yazılır.
        document = certificate.permit_document
        if not document.issue_date:
            document.issue_date = certificate.signed_at.date()
            document.save(update_fields=["issue_date"])

        notify_certificate_signed(certificate.permit_document, certificate)

        return Response(LicenseCertificateSerializer(certificate).data)


class PermitDocumentSchemaView(APIView):
    """Frontend forması bu endpoint-dən sahə siyahısını (fayl + manual) alır.
    GET /api/licenses/permit-documents/schema/?doc_type=<DOC_TYPES-dən biri>
    (bax: licenses/field_schema.py -> DOC_TYPES)
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        doc_type = request.query_params.get("doc_type")
        if doc_type not in dict(DOC_TYPES):
            valid = ", ".join(dict(DOC_TYPES).keys())
            return Response({"detail": f"doc_type bunlardan biri olmalıdır: {valid}."}, status=400)
        return Response(get_schema(doc_type))


class AnketTemplateDownloadView(APIView):
    """GET /api/licenses/permit-documents/anket-template/?doc_type=...&voen=...&applicant_name=...

    "2. Lisenziya anketi" bölməsi üçün doldurulacaq Word (.docx) şablonu yaradıb
    qaytarır. VÖEN (və məlumdursa müəssisə adı) sorğu parametrindən (frontend
    "Müraciətçi məlumatları" bölməsindəki cari dəyərləri göndərir) əvvəlcədən
    doldurulur - istifadəçi xarici VÖEN axtarışı/API-yə etibar etməli olmur, forma
    hansı VÖEN-i göstərirsə template də onu göstərir."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        doc_type = request.query_params.get("doc_type")
        if doc_type not in dict(DOC_TYPES):
            valid = ", ".join(dict(DOC_TYPES).keys())
            return Response({"detail": f"doc_type bunlardan biri olmalıdır: {valid}."}, status=400)

        voen = request.query_params.get("voen", "")
        applicant_name = request.query_params.get("applicant_name", "")

        schema = get_schema(doc_type)
        buffer = build_anket_template(schema, applicant_name=applicant_name, voen=voen)

        response = HttpResponse(
            buffer.read(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        response["Content-Disposition"] = f'attachment; filename="{doc_type}_anket_sablonu.docx"'
        return response


class AnketTemplateParseView(APIView):
    """POST /api/licenses/permit-documents/anket-parse/  (multipart: file, doc_type)

    Doldurulmuş Word şablonunu oxuyub "2. Lisenziya anketi" sahələrinin dəyərlərini
    çıxarır. Frontend bu dəyərləri birbaşa formValues-a yazır - istifadəçi hər sahəni
    əl ilə doldurmaq məcburiyyətində qalmır."""
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        doc_type = request.data.get("doc_type")
        if doc_type not in dict(DOC_TYPES):
            valid = ", ".join(dict(DOC_TYPES).keys())
            return Response({"detail": f"doc_type bunlardan biri olmalıdır: {valid}."}, status=400)

        uploaded = request.FILES.get("file")
        if not uploaded:
            return Response({"detail": "\"file\" (.docx) tələb olunur."}, status=400)

        schema = get_schema(doc_type)

        try:
            result = parse_anket_template(uploaded, schema)
        except Exception:
            return Response(
                {"detail": "Fayl oxuna bilmədi. Zəhmət olmasa \"Şablonu yüklə\" ilə əldə etdiyiniz "
                            ".docx faylını dəyişməyin, yalnız \"Dəyər\" sütununu doldurun."},
                status=400,
            )

        return Response(result)


class ApprovalSettingsView(APIView):
    """Hər lisenziya kateqoriyası üçün AYRICA tənzimlənən keçid: mərhələli təsdiq açıq/qapalıdır
    (bax ApprovalSettings, PermitDocument.save). Bir kateqoriyanı söndürmək digərlərinə təsir etmir.

    GET  ?doc_type=xususi_lisenziya  - yalnız həmin kateqoriyanın vəziyyəti (sənəd yaratma səhifəsi
                                düymə mətnini seçmək üçün istifadə edir).
    GET  (parametrsiz)       - BÜTÜN kateqoriyaların siyahısı (Təsdiq axını səhifəsindəki
                                switcher-lər üçün).
    PATCH {"doc_type": "xususi_lisenziya", "staged_approval_enabled": false} - yalnız admin/superuser.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        doc_type = request.query_params.get("doc_type")
        if doc_type:
            if doc_type not in dict(DOC_TYPES):
                return Response({"detail": "doc_type düzgün göndərilməyib."}, status=400)
            return Response(ApprovalSettingsSerializer(ApprovalSettings.get_for(doc_type)).data)

        current = ApprovalSettings.all_as_dict()
        return Response([
            {"doc_type": dt, "label": label, "staged_approval_enabled": current[dt]}
            for dt, label in APPROVAL_FLOW_DOC_TYPES
        ])

    def patch(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return Response({"detail": "Bu əməliyyat üçün icazəniz yoxdur."}, status=403)

        doc_type = request.data.get("doc_type")
        if doc_type not in dict(DOC_TYPES):
            return Response({"detail": "doc_type düzgün göndərilməyib."}, status=400)

        settings_obj = ApprovalSettings.get_for(doc_type)
        serializer = ApprovalSettingsSerializer(settings_obj, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user)
        return Response(serializer.data)


class SignerCandidatesView(APIView):
    """Lisenziya yarat formasındakı 'İmzalayan şəxs' seçimi - yalnız rəhbərlik (nazir, nazir müavinləri)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from licenses.signers import signer_candidates
        return Response(signer_candidates())


class ApplicantInfoView(APIView):
    """Image 3/4 - 'Müraciətçi məlumatları' bölməsini avtomatik doldurmaq üçün
    cari istifadəçinin təşkilatı və səlahiyyətli şəxslər siyahısı."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        org = request.user.organization
        if not org:
            return Response({"organization": None, "authorized_persons": []})

        # Meta.ordering ("person_type", "full_name") "əsas" şəxsi siyahının başına gətirir.
        persons = AuthorizedPerson.objects.filter(organization=org)
        return Response({
            "organization": {
                "id": org.id,
                "full_name": org.full_name,
                "voen": org.voen,
                "code": org.code,
            },
            "current_user": {
                "id": None, "person_type": "main",
                "full_name": f"{request.user.first_name} {request.user.last_name}".strip() or request.user.username,
                "fin_kod": request.user.fin_kod or "",
                "department": request.user.department.name if request.user.department_id else "",
                "position": request.user.position.name if request.user.position_id else "",
                "email": request.user.email or "", "phone": request.user.phone or "",
            },
            "authorized_persons": [
                {
                    "id": p.id, "person_type": p.person_type, "full_name": p.full_name,
                    "fin_kod": p.fin_kod, "department": p.department, "position": p.position,
                    "email": p.email, "phone": p.phone,
                } for p in persons
            ],
        })


class ReviewSummaryView(APIView):
    """Ana səhifədəki 'Təsdiq gözləyənlər' kartı üçün: istifadəçi təsdiq/yoxlama hüququna malikdirmi
    və hazırda onun qərarını gözləyən sənəd sayı (mərhələlər üzrə)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        is_reviewer = bool(user.is_superuser or user.is_staff or _user_is_any_approver(user))
        can_operator_review = is_main_admin(user) or is_operator(user)
        operator_pending = pending_for_operator(user).count() if can_operator_review else 0
        counts = {2: 0, 3: 0}
        if is_reviewer:
            for doc in PermitDocument.objects.filter(status="gozleyir", approval_stage__in=(2, 3)):
                if _user_can_approve_document(user, doc):
                    counts[doc.approval_stage] += 1
        return Response({"is_reviewer": is_reviewer, "stage1": operator_pending, "stage2": counts[2], "stage3": counts[3],
                         "total": counts[2] + counts[3],
                         "is_operator": can_operator_review, "operator_pending": operator_pending})


class PermitDocumentViewSet(viewsets.ModelViewSet):
    """İdxal/İxrac icazə sənədləri - Image 1 siyahısı və Image 2/3/4 yaratma axını."""
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    queryset = PermitDocument.objects.select_related("organization", "authorized_person", "certificate").prefetch_related("files")

    def retrieve(self, request, *args, **kwargs):
        # Təsdiq söndürülüb, amma sənədin rəsmi sənədi yoxdursa (əvvəl yaradılıb) - indi yaradılır.
        instance = self.get_object()
        if not hasattr(instance, "certificate"):
            instance.ensure_certificate_if_unapproved_flow()
            instance = self.get_queryset().get(pk=instance.pk)
        return Response(self.get_serializer(instance).data)
    def get_serializer_class(self):
        if self.action == "list":
            return PermitDocumentListSerializer
        if self.action == "create":
            return PermitDocumentCreateSerializer
        return PermitDocumentDetailSerializer

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user

        # 1. Superuser / staff -> bütün sənədləri görür
        if user.is_superuser or user.is_staff:
            pass

        # 2. Approver -> bütün təşkilatların sənədlərini görür
        elif _user_is_any_approver(user):
            pass

        elif is_operator(user):
            qs = qs.filter(
                models.Q(id__in=pending_for_operator(user).values("id"))
                | models.Q(operator_reviewed_by=user) | models.Q(created_by=user)
            )

        # 3. Qurum admini VƏ adi işçi -> öz təşkilatına (VƏ alt-təşkilatlarına) məxsus bütün
        # sənədləri görür - bura onların öz yaratdıqları sənədlər də daxildir, çünki öz
        # sənədlərinin təşkilatı da eyni təşkilatdır. Fərqli olan yalnız 'Sənədlərim'
        # (bax LicenseCertificateView) - o, YALNIZ istifadəçinin öz yaratdıqlarını göstərir.
        # Təşkilatı olmayan istifadəçi (nadir hal) yalnız öz yaratdıqlarını görür.
        else:
            org_ids = scoped_organization_ids(user)
            qs = qs.filter(organization_id__in=org_ids) if org_ids else qs.filter(created_by=user)

        if self.request.query_params.get("mine") in ("1", "true", "True"):
            qs = qs.filter(created_by=user)
        # ---------------------------------------------------------
        # Approval stage filter
        # ---------------------------------------------------------
        approval_stage_param = self.request.query_params.get("approval_stage")

        if approval_stage_param:
            try:
                stage = int(approval_stage_param)
            except (TypeError, ValueError):
                return qs.none()

            if stage == 1:
                # Yoxlama mərhələsi: operatorun növbəsi
                qs = qs.filter(id__in=pending_for_operator(user).values("id")) if (
                    is_main_admin(user) or is_operator(user) or user.is_staff
                ) else qs.none()
            else:
                qs = qs.filter(status="gozleyir", approval_stage=stage)
                if not user.is_superuser and not user.is_staff:
                    allowed_ids = [d.id for d in qs if _user_can_approve_document(user, d)]
                    qs = qs.filter(id__in=allowed_ids)

        # ---------------------------------------------------------
        # Digər filterlər
        # ---------------------------------------------------------
        doc_type = self.request.query_params.get("doc_type")
        status_param = self.request.query_params.get("status")
        search = self.request.query_params.get("search")

        if doc_type:
            qs = qs.filter(
                doc_type__in=[
                    t.strip()
                    for t in doc_type.split(",")
                    if t.strip()
                ]
            )

        if status_param:
            qs = qs.filter(status=status_param)

        if search:
            qs = qs.filter(
                models.Q(title__icontains=search) |
                models.Q(number__icontains=search)
            )

        return qs

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """Cari mərhələni təsdiqləyir. Body: {"comment": "..."} (könüllü)."""
        document = self.get_object()
        if not _user_can_approve_document(request.user, document):
            return Response({"detail": "Bu əməliyyat üçün icazəniz yoxdur."}, status=403)
        if document.status != "gozleyir":
            return Response({"detail": "Bu sənəd artıq yoxlanılıb."}, status=400)

        certificate = document.approve_stage(request.user, request.data.get("comment", ""))
        if document.status == "gozleyir" and document.approval_stage == 3:
            notify_stage3_signers(document)
        elif document.status == "aktiv" and certificate:
            notify_certificate_ready(document, certificate)
        out = PermitDocumentDetailSerializer(document, context={"request": request})
        return Response(out.data)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        """Sənədi rədd edir. Body: {"reason": "..."} (məcburidir)."""
        document = self.get_object()
        if not _user_can_approve_document(request.user, document):
            return Response({"detail": "Bu əməliyyat üçün icazəniz yoxdur."}, status=403)
        if document.status != "gozleyir":
            return Response({"detail": "Bu sənəd artıq yoxlanılıb."}, status=400)

        reason = (request.data.get("reason") or "").strip()
        if not reason:
            return Response({"detail": "Rədd səbəbi tələb olunur."}, status=400)

        document.reject(request.user, reason)
        out = PermitDocumentDetailSerializer(document, context={"request": request})
        return Response(out.data)

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        doc_type = serializer.validated_data.get("doc_type")
        if not _can_create_doc_type(request.user, doc_type):
            return Response(
                {"detail": "Bu kateqoriyada yeni sənəd yaratmaq üçün icazəniz yoxdur."},
                status=status.HTTP_403_FORBIDDEN,
            )

        schema = get_schema(doc_type)
        labels_by_key = {f["key"]: f["label"] for f in schema["file_fields"]}

        # Məcburi sənədlər bloklayıcı deyil: əvvəl 'qaralama', tamdırsa submit_if_complete göndərir.
        document = serializer.save(status="qaralama")

        for key, uploaded_file in request.FILES.items():
            if not key.startswith(FILE_FIELD_PREFIX):
                continue
            field_key = key[len(FILE_FIELD_PREFIX):]
            PermitDocumentFile.objects.create(
                document=document, field_key=field_key,
                field_label=labels_by_key.get(field_key, field_key),
                file=uploaded_file, original_name=uploaded_file.name,
            )

        submit_if_complete(document)
        document.refresh_from_db()

        out = PermitDocumentDetailSerializer(document, context={"request": request})
        return Response(out.data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["post"], url_path="upload-files")
    def upload_files(self, request, pk=None):
        document = self.get_object()
        user = request.user
        if document.status != "qaralama":
            return Response({"detail": "Fayl yalnız natamam (qaralama) sənədə əlavə oluna bilər."}, status=400)
        if not (document.created_by_id == user.id or user.is_staff or user.is_superuser
                or getattr(user, "is_org_admin", False)):
            return Response({"detail": "Bu sənədə fayl əlavə etmək üçün icazəniz yoxdur."}, status=403)

        labels_by_key = {f["key"]: f["label"] for f in get_schema(document.doc_type)["file_fields"]}
        saved = 0
        for key, uploaded_file in request.FILES.items():
            if not key.startswith(FILE_FIELD_PREFIX):
                continue
            field_key = key[len(FILE_FIELD_PREFIX):]
            if field_key not in labels_by_key:
                continue
            document.files.filter(field_key=field_key).delete()
            PermitDocumentFile.objects.create(
                document=document, field_key=field_key, field_label=labels_by_key[field_key],
                file=uploaded_file, original_name=uploaded_file.name,
            )
            saved += 1
        if not saved:
            return Response({"detail": "Heç bir fayl seçilməyib."}, status=400)

        submitted = submit_if_complete(document)
        document.refresh_from_db()
        data = dict(PermitDocumentDetailSerializer(document, context={"request": request}).data)
        data["submitted"] = submitted
        return Response(data)

    @action(detail=True, methods=["get"], url_path="history")
    def history(self, request, pk=None):
        """Sənədin hərəkət tarixçəsi (zaman xətti): yaradılma, göndərilmə, yoxlama, təsdiq, imza, rədd, dəyişikliklər."""
        doc = self.get_object()

        def who(u):
            return (f"{u.first_name} {u.last_name}".strip() or u.username) if u else ""

        ev = []

        def add(at, label, user, comment="", kind="info"):
            if at:
                ev.append({"at": at, "label": label, "user": who(user), "comment": comment or "", "kind": kind})

        add(doc.created_at, "Sənəd yaradıldı", doc.created_by)
        add(doc.submitted_at, "Yoxlamaya göndərildi", None)
        if doc.operator_decision:
            ok = doc.operator_decision == "ugurlu"
            add(doc.operator_reviewed_at, "Yoxlama: uğurlu" if ok else "Yoxlama: imtina",
                doc.operator_reviewed_by if request.user.is_staff or request.user.is_superuser else None,
                doc.operator_comment, "ok" if ok else "bad")
        add(doc.stage2_approved_at, "Təsdiq edildi", doc.stage2_approved_by, doc.stage2_comment, "ok")
        add(doc.stage3_approved_at, "İmzalandı (aktiv oldu)", doc.stage3_approved_by, doc.stage3_comment, "ok")
        if doc.status == "legv":
            add(doc.rejected_at, "Rədd edildi / ləğv olundu", doc.rejected_by, doc.rejection_reason, "bad")

        from audit.models import OperatorActivity
        edits = OperatorActivity.objects.filter(
            object_type="permit_document", object_id=doc.id, status_code__lt=400,
            action__in=("permit.put", "permit.patch", "permit.upload_files", "permit.delete"),
        )
        for a in edits:
            add(a.created_at, a.action_label, None, "", "info")
            ev[-1]["user"] = a.operator_name
        ev.sort(key=lambda e: e["at"])
        return Response({"results": ev})

    @action(detail=True, methods=["post"], url_path="operator-review")
    def operator_review(self, request, pk=None):
        document = self.get_object()
        review_document(
            document.pk, request.user,
            (request.data.get("decision") or "").strip(),
            request.data.get("comment") or "",
        )
        document.refresh_from_db()
        out = PermitDocumentDetailSerializer(document, context={"request": request})
        return Response(out.data)

class LicenseStatsOverviewView(APIView):
    """Hesabatlar -> Statistik məlumatlar səhifəsi üçün.

    GET /api/licenses/stats/overview/?doc_type=xususi_lisenziya&date_from=YYYY-MM-DD&date_to=YYYY-MM-DD&granularity=day|month|year

    - doc_type boş/göndərilməyibsə - BÜTÜN kateqoriyalar üzrə ümumi məlumat qaytarılır (əlavə
      olaraq 'by_doc_type' bölgüsü ilə - kateqoriyalar arası müqayisə üçün).
    - date_from/date_to göndərilməyibsə defolt son 12 ay istifadə olunur.
    - granularity vaxt oxunun necə qruplaşacağını təyin edir (gün/ay/il üzrə sənəd sayı).
    - Nəticə axtaran istifadəçinin əhatəsinə görə süzülür (bax scoped_organization_ids -
      Nazirlik admini/təsdiq icraçıları hamısını, qurum admini/işçi yalnız öz təşkilatının
      (və alt-təşkilatlarının) sənədlərini görür) - eyni qayda PermitDocumentViewSet-dədir.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        doc_type = (request.query_params.get("doc_type") or "").strip()
        granularity = request.query_params.get("granularity") or "month"
        if granularity not in _GRANULARITY_TRUNC:
            granularity = "month"

        valid_types = dict(DOC_TYPES)
        if doc_type and doc_type not in valid_types:
            return Response({"detail": "doc_type düzgün deyil."}, status=status.HTTP_400_BAD_REQUEST)

        today = timezone.localdate()
        date_from = parse_date(request.query_params.get("date_from") or "") or (today - timedelta(days=365))
        date_to = parse_date(request.query_params.get("date_to") or "") or today
        if date_from > date_to:
            date_from, date_to = date_to, date_from

        qs = PermitDocument.objects.filter(
            created_at__date__gte=date_from, created_at__date__lte=date_to,
        )
        if doc_type:
            qs = qs.filter(doc_type=doc_type)

        org_ids = scoped_organization_ids(user)
        if org_ids is not None:
            qs = qs.filter(organization_id__in=org_ids)

        total = qs.count()

        status_breakdown = {
            row["status"]: row["c"]
            for row in qs.values("status").annotate(c=Count("id")).order_by()
        }

        trunc = _GRANULARITY_TRUNC[granularity]
        series = [
            {
                "period": row["period"].isoformat() if hasattr(row["period"], "isoformat") else str(row["period"]),
                "count": row["c"],
            }
            for row in qs.annotate(period=trunc("created_at")).values("period").annotate(c=Count("id")).order_by("period")
        ]

        by_organization = [
            {
                "organization_id": row["organization_id"],
                "organization_name": row["organization__full_name"] or "Təşkilat təyin olunmayıb",
                "count": row["c"],
            }
            for row in (
                qs.values("organization_id", "organization__full_name")
                  .annotate(c=Count("id"))
                  .order_by("-c")
            )
        ]

        by_doc_type = []
        if not doc_type:
            dt_map = dict(DOC_TYPES)
            by_doc_type = [
                {"doc_type": row["doc_type"], "label": dt_map.get(row["doc_type"], row["doc_type"]), "count": row["c"]}
                for row in qs.values("doc_type").annotate(c=Count("id")).order_by("-c")
            ]

        return Response({
            "doc_type": doc_type or None,
            "label": valid_types.get(doc_type) if doc_type else "Bütün növlər",
            "doc_types": DOC_TYPES_PAYLOAD,
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "granularity": granularity,
            "total": total,
            "status_breakdown": status_breakdown,
            "series": series,
            "by_organization": by_organization,
            "by_doc_type": by_doc_type,
        })