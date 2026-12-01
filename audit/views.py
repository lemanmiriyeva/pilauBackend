from django.db.models import Q
from django.utils.dateparse import parse_date
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from audit.models import AuditLog, OperatorActivity


def _can_view_history(user) -> bool:
    return bool(user.is_authenticated and (user.is_superuser or user.is_staff))


def _paging(p):
    try:
        return max(1, min(int(p.get("limit", 100)), 500)), max(0, int(p.get("offset", 0)))
    except ValueError:
        return 100, 0


class ActivityHistoryView(APIView):
    """GET /api/audit/history/ - bütün istifadəçilərin hərəkət tarixçəsi (yalnız admin).
    Filterlər: user=<id>, object_type, date_from, date_to, q; limit (maks 500), offset."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not _can_view_history(request.user):
            raise PermissionDenied("Hərəkət tarixçəsinə baxmaq icazəniz yoxdur.")
        from authentication.models import User

        p = request.query_params
        qs = OperatorActivity.objects.select_related("organization")
        if p.get("user"):
            qs = qs.filter(operator_id=p["user"])
        if p.get("object_type"):
            qs = qs.filter(object_type=p["object_type"])
        d_from, d_to = parse_date(p.get("date_from") or ""), parse_date(p.get("date_to") or "")
        if d_from:
            qs = qs.filter(created_at__date__gte=d_from)
        if d_to:
            qs = qs.filter(created_at__date__lte=d_to)
        if p.get("only_changes") in ("1", "true"):
            qs = qs.exclude(method="GET")
        q = (p.get("q") or "").strip()
        if q:
            qs = qs.filter(
                Q(action_label__icontains=q) | Q(object_label__icontains=q)
                | Q(operator_name__icontains=q) | Q(operator_username__icontains=q) | Q(path__icontains=q)
            )
        limit, offset = _paging(p)
        total = qs.count()
        user_ids = OperatorActivity.objects.exclude(operator__isnull=True).values_list("operator_id", flat=True).distinct()
        users = User.objects.filter(id__in=list(user_ids)).order_by("first_name", "last_name")
        return Response({
            "total": total,
            "users": [{"id": u.id, "name": f"{u.first_name} {u.last_name}".strip() or u.username} for u in users],
            "object_types": [{"key": k, "label": v} for k, v in OperatorActivity.OBJECT_TYPES],
            "results": [
                {
                    "id": a.id, "created_at": a.created_at,
                    "user_id": a.operator_id, "user_name": a.operator_name, "username": a.operator_username,
                    "action": a.action, "action_label": a.action_label,
                    "object_type": a.object_type, "object_id": a.object_id, "object_label": a.object_label,
                    "organization_name": a.organization.full_name if a.organization_id else "",
                    "method": a.method, "path": a.path, "status_code": a.status_code,
                    "ip_address": a.ip_address, "detail": a.detail,
                }
                for a in qs[offset:offset + limit]
            ],
        })


class SecurityHistoryView(APIView):
    """GET /api/audit/security/ - giriş/çıxış, uğursuz cəhdlər, blok və s. (AuditLog; yalnız admin)."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not _can_view_history(request.user):
            raise PermissionDenied("Hərəkət tarixçəsinə baxmaq icazəniz yoxdur.")
        p = request.query_params
        qs = AuditLog.objects.select_related("user").exclude(action="HTTP_REQUEST")
        if p.get("user"):
            qs = qs.filter(user_id=p["user"])
        if p.get("action"):
            qs = qs.filter(action=p["action"])
        d_from, d_to = parse_date(p.get("date_from") or ""), parse_date(p.get("date_to") or "")
        if d_from:
            qs = qs.filter(created_at__date__gte=d_from)
        if d_to:
            qs = qs.filter(created_at__date__lte=d_to)
        limit, offset = _paging(p)
        actions = list(AuditLog.objects.exclude(action="HTTP_REQUEST").values_list("action", flat=True).distinct())
        return Response({
            "total": qs.count(), "actions": sorted(actions),
            "results": [
                {"id": a.id, "created_at": a.created_at, "action": a.action,
                 "user_id": a.user_id, "user_name": (f"{a.user.first_name} {a.user.last_name}".strip() or a.user.username) if a.user_id else "",
                 "ip_address": a.ip_address, "detail": a.detail}
                for a in qs[offset:offset + limit]
            ],
        })
