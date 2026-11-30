"""Sənədi imzalaya biləcək şəxslər - YALNIZ "İmza hüququ" (User.can_sign) olan MSN işçiləri (rəhbərlik).

İmza hüququnu İnzibatçı paneli -> İstifadəçilər formasında Nazirlik admini verir (yalnız MSN
işçilərinə). Həm Lisenziya yarat formasındakı "İmzalayan şəxs" seçimi, həm də Təsdiq axını ekranının
"İmzalama" mərhələsi eyni siyahını istifadə edir. Məzuniyyətdəki işçilər siyahıda görünür, amma
`on_leave=True` ilə işarələnir və imzalayan kimi seçilə bilmir."""
from authentication.models import User


def signer_candidates_qs():
    return (
        User.objects.filter(can_sign=True, is_active=True)
        .select_related("department", "position")
        .order_by("first_name", "last_name")
    )


def serialize_signer(u):
    return {
        "id": u.id,
        "full_name": f"{u.first_name} {u.last_name}".strip() or u.username,
        "department": u.department.name if u.department else "",
        "position": u.position.name if u.position else "",
        "on_leave": u.is_on_leave,
    }


def signer_candidates():
    return [serialize_signer(u) for u in signer_candidates_qs()]


def available_signer_ids():
    """İmzalaya biləcək və hazırda məzuniyyətdə olmayan istifadəçi id-ləri."""
    return {u.id for u in signer_candidates_qs() if not u.is_on_leave}
