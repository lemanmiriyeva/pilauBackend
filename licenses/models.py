from django.conf import settings
from django.db import models
from django.utils import timezone

from licenses.field_schema import (
    APPROVAL_LISENZIYA_TYPES, DOC_TYPES, LISENZIYA_DOC_TYPES, LISENZIYA_KATEQORIYA_LABELS, STATUS_CHOICES,
    SUBMISSION_MODES, bend_keys_for_activity, compute_lisenziya_kateqoriya, config_doc_type,
)


# 3 mərhələ: 1 - Yoxlama (operator), 2 - Təsdiq (təsdiq hüququ olanlar), 3 - İmzalama (imza hüququ olanlar).
APPROVAL_STAGE_CHOICES = (
    (1, "Yoxlama"),
    (2, "Təsdiq"),
    (3, "İmzalama"),
)
APPROVAL_STAGE_LABELS = {1: "Yoxlama", 2: "Təsdiq", 3: "İmzalama"}


class ApprovalSettings(models.Model):
    doc_type = models.CharField("Lisenziya kateqoriyası", max_length=20, choices=DOC_TYPES, unique=True)
    staged_approval_enabled = models.BooleanField("Mərhələli təsdiq aktivdir", default=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Təsdiq tənzimləməsi"
        verbose_name_plural = "Təsdiq tənzimləmələri"
        ordering = ["doc_type"]

    def __str__(self):
        state = "AÇIQ" if self.staged_approval_enabled else "SÖNÜK"
        return f"{self.get_doc_type_display()}: Mərhələli təsdiq {state}"

    @classmethod
    def get_for(cls, doc_type: str) -> "ApprovalSettings":
        obj, _ = cls.objects.get_or_create(doc_type=config_doc_type(doc_type))
        return obj

    @classmethod
    def all_as_dict(cls) -> dict:
        existing = {row.doc_type: row.staged_approval_enabled for row in cls.objects.all()}
        current = {dt: existing.get(dt, True) for dt, _ in DOC_TYPES}
        for dt in APPROVAL_LISENZIYA_TYPES:  # 3 lisenziya növü eyni tənzimləməni paylaşır
            current[dt] = current[config_doc_type(dt)]
        return current


def _default_number(doc_type: str) -> str:
    year = timezone.now().year
    count = PermitDocument.objects.filter(
        number__startswith=f"LSN-{year}-"
    ).count() + 1
    return f"LSN-{year}-{count:04d}"


class PermitDocument(models.Model):
    """İdxal / İxrac icazə sənədi (Image 1/2/3/4)."""

    doc_type = models.CharField("Növ", max_length=20, choices=DOC_TYPES)
    number = models.CharField("Sənəd nömrəsi", max_length=30, unique=True, blank=True)
    title = models.CharField("Başlıq", max_length=255, blank=True)

    submission_mode = models.CharField(
        "Müraciət üsulu", max_length=10, choices=SUBMISSION_MODES, default="file"
    )
    is_confidential = models.BooleanField("Məxfi lisenziya", default=False)
    form_data = models.JSONField("Elektron müraciət forması cavabları", default=dict, blank=True)

    # --- Müraciətçi məlumatları (snapshot - Organization/AuthorizedPerson-dan götürülür) ---
    organization = models.ForeignKey(
        "organizations.Organization", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="permit_documents",
    )
    authorized_person = models.ForeignKey(
        "organizations.AuthorizedPerson", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="permit_documents",
    )
    # Sənədi imzalayan rəhbər (nazir / nazir müavini) - Lisenziya yarat formasında seçilir.
    # Boşdursa Təsdiq axınındakı (DocumentWorkflowConfig.signer_user) imzalayan istifadə olunur.
    signer = models.ForeignKey(
        "authentication.User", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="signed_documents",
    )
    applicant_name = models.CharField("Müraciətçi müəssisənin tam adı", max_length=255, blank=True)
    voen = models.CharField("VÖEN", max_length=20, blank=True)
    fin_kod = models.CharField("FİN kod", max_length=10, blank=True)
    department = models.CharField("Departament/Şöbə", max_length=255, blank=True)
    position = models.CharField("Vəzifə", max_length=255, blank=True)
    phone = models.CharField("Telefon nömrəsi", max_length=20, blank=True)
    email = models.EmailField("Elektron poçt ünvanı", blank=True)

    issue_date = models.DateField("Verilmə tarixi", null=True, blank=True)
    expiry_date = models.DateField("Bitmə tarixi", null=True, blank=True)
    status = models.CharField("Status", max_length=20, choices=STATUS_CHOICES, default="gozleyir")

    # --- Mərhələli təsdiq (bax ApprovalSettings, permissions_module 'tesdiq-merhele-1/2' modulları) ---
    # 'status'=='gozleyir' olduğu müddətcə sənəd hansı mərhələdə olduğunu göstərir.
    approval_stage = models.PositiveSmallIntegerField(
        "Təsdiq mərhələsi", choices=APPROVAL_STAGE_CHOICES, default=1
    )
    stage1_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="stage1_approved_documents",
    )
    stage1_approved_at = models.DateTimeField(null=True, blank=True)
    stage1_comment = models.TextField("1-ci mərhələ qeydi", blank=True)
    stage2_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="stage2_approved_documents",
    )
    stage2_approved_at = models.DateTimeField(null=True, blank=True)
    stage2_comment = models.TextField("2-ci mərhələ qeydi", blank=True)
    stage3_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="stage3_approved_documents",
    )
    stage3_approved_at = models.DateTimeField(null=True, blank=True)
    stage3_comment = models.TextField("3-cü mərhələ (imza) qeydi", blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="rejected_documents",
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField("Rədd səbəbi", blank=True)
    submitted_at = models.DateTimeField("Yoxlamaya göndərilmə vaxtı", null=True, blank=True)
    operator_decision = models.CharField(
        "Operator qərarı", max_length=10, blank=True,
        choices=(("ugurlu", "Uğurlu"), ("imtina", "İmtina")),
    )
    operator_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="operator_reviewed_documents",
    )
    operator_reviewed_at = models.DateTimeField(null=True, blank=True)
    operator_comment = models.TextField("Operator qeydi / imtina səbəbi", blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="permit_documents",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "İdxal/İxrac icazə sənədi"
        verbose_name_plural = "İdxal/İxrac icazə sənədləri"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.number} - {self.title or self.get_doc_type_display()}"

    def save(self, *args, **kwargs):
        creating = self._state.adding

        # "Lisenziya" (Xüsusi/Ümumi) üçün kateqoriyanı istifadəçi seçmir - istinad
        # maddəsindəki bəndlərin hamısı işarələnibsə Ümumi, əks halda Xüsusi olur.
        # Frontend tək bir "Yeni lisenziya" forması göstərir və doc_type üçün
        # "xususi_lisenziya"/"umumi_lisenziya"-dan hər hansı birini (fərq etməz)
        # göndərir - əsl dəyəri həmişə burada, backend-də təyin olunur.
        if self.doc_type in LISENZIYA_DOC_TYPES:
            fd = self.form_data or {}
            area = fd.get("fealiyyet_sahesi")
            # Yalnız seçilmiş fəaliyyət sahəsinin bəndləri qəbul olunur (digərləri atılır).
            allowed = bend_keys_for_activity(area)
            selected_bends = [k for k in (fd.get("istinad_maddesi_bendleri") or []) if k in allowed]
            self.doc_type = compute_lisenziya_kateqoriya(selected_bends, area)
            self.form_data = {
                **fd,
                "istinad_maddesi_bendleri": selected_bends,
                "kateqoriya": LISENZIYA_KATEQORIYA_LABELS[self.doc_type],
            }

        if not self.number:
            # Lisenziya nömrəsi əl ilə daxil edilir - sənəd nömrəsi də həmin dəyərdir.
            manual = str((self.form_data or {}).get("lisenziya_nomresi") or "").strip()
            self.number = manual[:30] if manual and self.doc_type in APPROVAL_LISENZIYA_TYPES else _default_number(self.doc_type)
        # Bu kateqoriyada mərhələli təsdiq söndürülübsə, yeni sənəd birbaşa aktiv olaraq
        # yaradılır - bax ApprovalSettings, licenses/views.py PermitDocumentCreateSerializer.
        if creating and self.status == "gozleyir" and not ApprovalSettings.get_for(self.doc_type).staged_approval_enabled:
            self.status = "aktiv"
        # Sənəd aktiv olan anda (təsdiq söndürülübsə dərhal, əks halda son mərhələdə) verilmə tarixi
        # boşdursa bu günə təyin olunur.
        if self.status == "aktiv" and not self.issue_date:
            self.issue_date = timezone.localdate()
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = list(kwargs["update_fields"]) + ["issue_date"]
        super().save(*args, **kwargs)
        self.ensure_certificate_if_unapproved_flow()

    def ensure_certificate_if_unapproved_flow(self):
        """Mərhələli təsdiq bu kateqoriyada SÖNÜKDÜRSƏ və sənəd aktivdirsə, rəsmi sənəd (sertifikat)
        həmişə mövcud olmalıdır - əvvəl yalnız 'göndər' axınında yaranırdı, digər yollarla (köhnə
        sənədlər, birbaşa aktiv yaradılma) 'Rəsmi sənəd hələ yaradılmayıb' qalırdı."""
        if self.pk and self.status == "aktiv" \
                and not ApprovalSettings.get_for(self.doc_type).staged_approval_enabled \
                and not LicenseCertificate.objects.filter(permit_document_id=self.pk).exists():
            LicenseCertificate.objects.create(permit_document=self, form_data=self.form_data)

    def approve_stage(self, user, comment: str = "") -> "LicenseCertificate | None":
        """Cari mərhələni təsdiqləyir (operator yoxlamasından SONRA):
          2 - Təsdiq   -> 3 - İmzalama
          3 - İmzalama -> sənəd 'aktiv' olur və rəsmi sənəd (sertifikat) yaranır.
        1-ci mərhələ (Yoxlama) operator tərəfindən workflow.operators.review_document ilə keçilir."""
        now = timezone.now()
        certificate = None
        if self.approval_stage == 2:
            self.stage2_approved_by = user
            self.stage2_approved_at = now
            self.stage2_comment = comment
            self.approval_stage = 3
        elif self.approval_stage == 3:
            self.stage3_approved_by = user
            self.stage3_approved_at = now
            self.stage3_comment = comment
            if not self.signer_id:
                self.signer = user
            self.status = "aktiv"
        else:
            raise ValueError("Bu mərhələ təsdiq ilə keçilmir (operator yoxlaması).")
        self.save()

        if self.status == "aktiv":
            certificate, _ = LicenseCertificate.objects.get_or_create(
                permit_document=self, defaults={"form_data": self.form_data}
            )
        return certificate

    def reject(self, user, reason: str) -> None:
        self.status = "legv"
        self.rejected_by = user
        self.rejected_at = timezone.now()
        self.rejection_reason = reason
        self.save()


class PermitDocumentFile(models.Model):


    document = models.ForeignKey(PermitDocument, on_delete=models.CASCADE, related_name="files")
    field_key = models.SlugField("Sahə açarı", max_length=100)
    field_label = models.CharField("Sahə adı", max_length=255, blank=True)
    file = models.FileField("Fayl", upload_to="permit_documents/%Y/%m/")
    original_name = models.CharField("Orijinal fayl adı", max_length=255, blank=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "İcazə sənədi faylı"
        verbose_name_plural = "İcazə sənədi faylları"

    def __str__(self):
        return f"{self.document.number} - {self.field_label or self.field_key}"


def _default_certificate_number() -> str:
    year = timezone.now().year
    count = LicenseCertificate.objects.filter(number__startswith=f"SND-{year}-").count() + 1
    return f"SND-{year}-{count:04d}"


class LicenseCertificate(models.Model):


    STATUS_CHOICES = (
        ("qaralama", "Qaralama"),
        ("tamamlandi", "Tamamlandı"),
    )

    SIGNATURE_METHOD_CHOICES = (
        ("sim", "SİM İmza"),
        ("asan", "Asan İmza"),
    )

    permit_document = models.OneToOneField(
        PermitDocument, on_delete=models.CASCADE, related_name="certificate",
    )
    number = models.CharField("Sənəd nömrəsi", max_length=30, unique=True, blank=True)
    form_data = models.JSONField("Lisenziya anketi (snapshot)", default=dict, blank=True)
    status = models.CharField("Status", max_length=20, choices=STATUS_CHOICES, default="qaralama")

    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="completed_certificates",
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    is_signed = models.BooleanField("İmzalanıb", default=False)
    signature_method = models.CharField(
        "İmza üsulu", max_length=10, choices=SIGNATURE_METHOD_CHOICES, blank=True
    )
    signed_phone = models.CharField("İmza üçün istifadə olunan nömrə", max_length=20, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Lisenziya sənədi"
        verbose_name_plural = "Lisenziya sənədləri"
        ordering = ["-created_at"]

    def __str__(self):
        return self.number or f"Sənəd #{self.pk}"

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = _default_certificate_number()
        super().save(*args, **kwargs)

    def mark_completed(self, user) -> None:
        self.status = "tamamlandi"
        self.completed_by = user
        self.completed_at = timezone.now()
        self.save()