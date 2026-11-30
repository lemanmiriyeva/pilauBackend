"""Sənədin 'natamam (qaralama)' -> 'yoxlamaya göndərildi' keçidi.

Məcburi sənədlər artıq yaradılma anında bloklayıcı deyil: bir və ya bir neçə məcburi fayl
çatışmırsa sənəd 'qaralama' (natamam) statusunda qalır. Çatışmayan fayllar yükləndikdə
(və ya yaradılma anında hamısı varsa) submit_if_complete() sənədi növbəti addıma göndərir.
"""
from django.conf import settings
from django.utils import timezone

from licenses.field_schema import APPROVAL_LISENZIYA_TYPES, get_schema
from licenses.models import ApprovalSettings, LicenseCertificate


def missing_required_files(document) -> list:
    """Hələ yüklənməmiş məcburi faylların siyahısı: [{'key': ..., 'label': ...}]."""
    if document.is_confidential:
        return []
    schema = get_schema(document.doc_type)
    uploaded = set(document.files.values_list("field_key", flat=True))
    return [
        {"key": f["key"], "label": f["label"]}
        for f in schema["file_fields"]
        if f.get("required") and f["key"] not in uploaded
    ]


def submit_if_complete(document) -> bool:
    """Sənəd qaralamadadırsa və bütün məcburi fayllar yüklənibsə - onu göndərir.

    Növbəti addım:
      - kateqoriyada mərhələli təsdiq söndürülübsə -> birbaşa 'aktiv' + sertifikat;
      - əks halda                                  -> 'yoxlamada', 1-ci mərhələ (operator yoxlaması).
    Sonra: Təsdiq (təsdiq hüququ olanlar) -> İmzalama (imza hüququ olanlar), bax PermitDocument.approve_stage.
    """
    if document.status != "qaralama":
        return False

    # Köhnə lisenziyaların yerləşdirilməsi (müvəqqəti): sənəd çatışmasa da natamam qalmır,
    # yoxlamaya göndərilmir - birbaşa aktiv + "yoxlanılmış". Bax settings.LEGACY_LICENSE_IMPORT_MODE.
    if getattr(settings, "LEGACY_LICENSE_IMPORT_MODE", False) and document.doc_type in APPROVAL_LISENZIYA_TYPES:
        return _activate_as_verified(document)
    if missing_required_files(document):
        return False

    from workflow.notify import notify_certificate_ready
    from workflow.operators import notify_operators

    document.submitted_at = timezone.now()
    document.approval_stage = 1

    if not ApprovalSettings.get_for(document.doc_type).staged_approval_enabled:
        document.status = "aktiv"
        document.save()
        certificate, _ = LicenseCertificate.objects.get_or_create(
            permit_document=document, defaults={"form_data": document.form_data}
        )
        notify_certificate_ready(document, certificate)
    else:
        # 1-ci mərhələ: Yoxlama - operator yoxlayır (ad seçilmir). Sənədi yaradan operatordursa yalnız
        # ona, deyilsə bütün operatorlara düşür.
        document.status = "yoxlamada"
        document.save()
        notify_operators(document)
    return True

def _activate_as_verified(document) -> bool:
    now = timezone.now()
    who = document.created_by
    note = "Köhnə lisenziya - sistemə yerləşdirmə rejimi (avtomatik yoxlanılmış)."
    document.submitted_at = now
    document.approval_stage = 3
    document.stage2_approved_by, document.stage2_approved_at, document.stage2_comment = who, now, note
    document.stage3_approved_by, document.stage3_approved_at, document.stage3_comment = who, now, note
    document.operator_decision = "ugurlu"
    document.operator_reviewed_by, document.operator_reviewed_at, document.operator_comment = who, now, note
    document.status = "aktiv"
    document.save()
    LicenseCertificate.objects.get_or_create(permit_document=document, defaults={"form_data": document.form_data})
    return True
