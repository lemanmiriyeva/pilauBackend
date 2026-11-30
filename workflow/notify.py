"""
Sənəd mərhələləri (Yoxlama -> Təsdiq -> İmzalama) dəyişəndə icraçılara bildiriş + e-poçt göndərmək üçün köməkçi.

E-poçt HTTP cavabını gecikdirməsin deyə ayrıca thread-də (fire-and-forget) göndərilir -
sistemdə hələ Celery/RQ kimi tapşırıq növbəsi olmadığı üçün ən sadə etibarlı yanaşma budur.
send_mail_to onsuz da özü xəta halında sakitcə logla kifayətlənir (bax authentication.utils),
ona görə e-poçt problemi sənəd yaradılmasını heç vaxt pozmur.
"""
import threading

from licenses.field_schema import config_doc_type
from workflow.models import DocumentWorkflowConfig, Notification

DOC_TYPE_LIST_ROUTE = {
    "ixrac": "/modullar/lisenziya-senedler/idxal-ixrac",
    "idxal": "/modullar/lisenziya-senedler/idxal-ixrac",
    "istehsal": "/modullar/lisenziya-senedler/lisenziya",
    "xususi_lisenziya": "/modullar/lisenziya-senedler/lisenziya",
    "umumi_lisenziya": "/modullar/lisenziya-senedler/lisenziya",
    "xususi_satis": "/modullar/lisenziya-senedler/xususi-satis",
    "gomrukden_azadolma": "/modullar/lisenziya-senedler/edv-guzesti",
    "edvden_azadolma": "/modullar/lisenziya-senedler/edv-guzesti",
    
}


def _send_email_async(to_email: str, subject: str, body: str) -> None:
    if not to_email:
        return
    from authentication.utils import send_mail_to
    threading.Thread(target=send_mail_to, args=(to_email, subject, body), daemon=True).start()


def _doc_link(document) -> str:
    return f"{DOC_TYPE_LIST_ROUTE.get(document.doc_type, '/modullar/lisenziya-senedler')}/{document.id}"


def _on_duty(users):
    """Məzuniyyətdə olanlara bildiriş göndərilmir."""
    return [u for u in users if u.is_active and not u.is_on_leave]


def _send(users, title, body, link):
    users = _on_duty(users)
    if not users:
        return
    Notification.objects.bulk_create([Notification(recipient=u, title=title, body=body, link=link) for u in users])
    for u in users:
        _send_email_async(u.email, title, body)


def _config(document):
    from workflow.models import DocumentWorkflowConfig
    return DocumentWorkflowConfig.objects.filter(doc_type=config_doc_type(document.doc_type)).first()


def designated_approver(document):
    """Təsdiq axını ekranında bu sənəd növü üçün konkret təsdiq edən seçilibsə (və məzuniyyətdə deyilsə) - o."""
    cfg = _config(document)
    u = cfg.stage2_user if cfg and cfg.stage2_user_id else None
    return u if u and u.is_active and not u.is_on_leave else None


def designated_signer(document):
    """İmzalayan: sənəddə seçilmiş şəxs, yoxsa 'Təsdiq axını' ekranında seçilmiş şəxs (məzuniyyətdə deyilsə)."""
    cfg = _config(document)
    for u in (document.signer if document.signer_id else None, cfg.signer_user if cfg and cfg.signer_user_id else None):
        if u and u.is_active and not u.is_on_leave:
            return u
    return None


def approver_users(document):
    """2-ci mərhələ (Təsdiq): seçilmiş təsdiq edən varsa - yalnız o, yoxsa bu kateqoriya üzrə təsdiq hüququ olanlar."""
    from authentication.models import User
    from workflow.models import ApproverPermission

    chosen = designated_approver(document)
    if chosen:
        return [chosen]
    ids = ApproverPermission.objects.filter(
        doc_type=config_doc_type(document.doc_type), can_approve=True,
    ).values_list("user_id", flat=True)
    users = list(User.objects.filter(id__in=ids, is_active=True))
    # hamı məzuniyyətdədirsə sənəd ilişib qalmasın deyə hamısı qalır
    return [u for u in users if not u.is_on_leave] or users


def signer_users(document):
    """3-cü mərhələ (İmzalama): seçilmiş imzalayan varsa - yalnız o, əks halda imza hüququ olan (məzuniyyətdə olmayan) hamı."""
    from authentication.models import User

    chosen = designated_signer(document)
    if chosen:
        return [chosen]
    users = list(User.objects.filter(can_sign=True, is_active=True))
    return [u for u in users if not u.is_on_leave] or users


def notify_stage2_reviewer(document) -> None:
    """Operator yoxlamasından sonra sənəd Təsdiq mərhələsinə keçir - təsdiq hüququ olanlara bildiriş."""
    _send(
        approver_users(document),
        f"Sənəd təsdiqinizi gözləyir — {document.number}",
        f"{document.get_doc_type_display()} kateqoriyasında {document.number} nömrəli sənəd "
        f"operator yoxlamasını keçdi və təsdiqinizi gözləyir.",
        _doc_link(document),
    )


def notify_stage3_signers(document) -> None:
    """Sənəd İmzalama mərhələsinə keçir - imza hüququ olan şəxs(lər)ə bildiriş."""
    _send(
        signer_users(document),
        f"Sənəd imzanızı gözləyir — {document.number}",
        f"{document.get_doc_type_display()} kateqoriyasında {document.number} nömrəli sənəd "
        f"təsdiqləndi və imzanızı gözləyir.",
        _doc_link(document),
    )


def notify_certificate_ready(document, certificate) -> None:
    """Lisenziya BÜTÜN mərhələlərdən keçib təsdiqləndikdə (ya da mərhələli təsdiq
    söndürülübsə, sənəd yaradılan kimi) çağırılır - müraciəti göndərən şəxsə (created_by)
    lisenziyasının hazır olduğunu bildirir və rəsmi sənədin göstərildiyi səhifəyə yönləndirir."""
    recipient = document.created_by
    if not recipient or not recipient.is_active:
        return

    title = f"Lisenziyanız təsdiqləndi — {document.number}"
    body = (
        f"{document.get_doc_type_display()} kateqoriyasında {document.number} nömrəli "
        f"müraciətiniz təsdiqləndi. Rəsmi sənədinizi görmək üçün klikləyin."
    )
    link = f"/lisenziya-icazeleri/sened/{certificate.id}"

    Notification.objects.create(recipient=recipient, title=title, body=body, link=link)
    _send_email_async(recipient.email, title, body)


def notify_certificate_signed(document, certificate) -> None:
    """Sertifikat SİM İmza / Asan İmza ilə imzalandıqda çağırılır (bax
    licenses.views.LicenseCertificateView.sign) - müraciəti göndərən şəxsə (created_by)
    sənədin artıq imzalandığını bildirir."""
    recipient = document.created_by
    if not recipient or not recipient.is_active:
        return

    method_label = certificate.get_signature_method_display() or "elektron imza"
    title = f"Lisenziyanız imzalandı — {document.number}"
    body = (
        f"{document.get_doc_type_display()} kateqoriyasında {document.number} nömrəli "
        f"sənədiniz {method_label} ilə imzalandı."
    )
    link = f"/lisenziya-icazeleri/sened/{certificate.id}"

    Notification.objects.create(recipient=recipient, title=title, body=body, link=link)
    _send_email_async(recipient.email, title, body)