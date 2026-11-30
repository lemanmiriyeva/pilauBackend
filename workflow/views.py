from django.db.models import Q
from django.shortcuts import get_object_or_404

from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from licenses.field_schema import APPROVAL_FLOW_DOC_TYPES, DOC_TYPES

from organizations.permissions import (
    IsStaffOrOrgAdmin,
    is_full_admin,
    is_org_admin,
    scoped_organization_ids,
)

from organizations.models import Organization

from authentication.models import User

from workflow.models import (
    ApproverPermission,
    Notification,
    OrgReviewerPermission,
    OrgStage2Setting,
    OrganizationStage1Approver,
    DocumentWorkflowConfig,
)

from workflow.serializers import (
    NotificationSerializer,
    OrgStage2SettingToggleSerializer,
    PermissionToggleSerializer,
    WorkflowConfigUpdateSerializer,
)

# ============================================================================
# DOCUMENT TYPES
# ============================================================================

DOC_TYPES_PAYLOAD = [
    {
        "key": key,
        "label": label,
    }
    for key, label in APPROVAL_FLOW_DOC_TYPES
]


# ============================================================================
# USER ROW HELPER
# ============================================================================

def _user_row(user, permissions_by_user, doc_type_keys):
    """
    Workflow permission ekranlarında istifadəçi məlumatlarını
    frontend üçün JSON serializable formada qaytarır.

    Vacib:
        department və position ForeignKey obyektidir.
        Onları birbaşa Response-a vermək olmaz.

        Səhv:
            "department": user.department

        Düzgün:
            "department": user.department.name if user.department else ""

    """

    row_permissions = permissions_by_user.get(
        user.id,
        {}
    )

    return {
        "id": user.id,

        "full_name": (
                f"{user.first_name} {user.last_name}".strip()
                or user.username
        ),

        "username": user.username,

        "department": (
            user.department.name
            if user.department
            else ""
        ),

        "position": (
            user.position.name
            if user.position
            else ""
        ),

        "is_org_admin": user.is_org_admin,

        "permissions": {
            dt: row_permissions.get(dt, False)
            for dt in doc_type_keys
        },
    }


# ============================================================================
# ORGANIZATION RESOLVER
# ============================================================================

def _resolve_organization_for_org_admin_screen(request):
    """
    Qurum admini:
        öz təşkilatını istifadə edir.

    Nazirlik admini:
        ?organization=<id> göndərməlidir.

    Qurum admini başqa təşkilata baxa bilməz.
    """

    requested_id = (
            request.query_params.get("organization")
            or request.data.get("organization")
    )

    user = request.user

    # ------------------------------------------------------------------------
    # FULL ADMIN
    # ------------------------------------------------------------------------

    if is_full_admin(user):

        if not requested_id:
            return None, Response(
                {
                    "detail": (
                        "Nazirlik admini üçün "
                        "'organization' parametri məcburidir."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return (
            get_object_or_404(
                Organization,
                pk=requested_id
            ),
            None,
        )

    # ------------------------------------------------------------------------
    # ORGANIZATION ADMIN
    # ------------------------------------------------------------------------

    if not is_org_admin(user):
        return None, Response(
            {
                "detail": (
                    "Bu əməliyyat yalnız "
                    "qurum adminləri üçündür."
                )
            },
            status=status.HTTP_403_FORBIDDEN,
        )

    # ------------------------------------------------------------------------
    # USER ORGANIZATION CHECK
    # ------------------------------------------------------------------------

    if not user.organization_id:
        return None, Response(
            {
                "detail": (
                    "İstifadəçinin təşkilatı "
                    "təyin olunmayıb."
                )
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    # ------------------------------------------------------------------------
    # OTHER ORGANIZATION CHECK
    # ------------------------------------------------------------------------

    if (
            requested_id
            and str(requested_id) != str(user.organization_id)
    ):
        return None, Response(
            {
                "detail": (
                    "Yalnız öz təşkilatınızın "
                    "icazələrini idarə edə bilərsiniz."
                )
            },
            status=status.HTTP_403_FORBIDDEN,
        )

    return user.organization, None


# ============================================================================
# STAGE 1 PERMISSIONS
# ============================================================================
# ============================================================================
# STAGE 1 PERMISSIONS
# ============================================================================

class Stage1PermissionsView(APIView):

    permission_classes = [
        IsStaffOrOrgAdmin
    ]

    doc_type_keys = [
        key for key, _ in APPROVAL_FLOW_DOC_TYPES
    ]

    def get(self, request):

        organization_id = request.query_params.get(
            "organization"
        )

        if not organization_id:
            return Response(
                {
                    "detail": "organization parametri tələb olunur."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        organization = get_object_or_404(
            Organization,
            pk=organization_id
        )

        _org_ids = scoped_organization_ids(request.user)
        if _org_ids is not None and organization.id not in _org_ids:
            return Response({"detail": "Bu təşkilata baxmaq hüququnuz yoxdur."}, status=403)

        # ------------------------------------------------------------
        # USERLƏR
        # ------------------------------------------------------------

        users = (
            User.objects
            .filter(
                organization=organization,
                is_active=True,
            )
            .filter(
                id__in=OrgReviewerPermission.objects.filter(
                    organization=organization,
                    can_review=True,
                ).values_list(
                    "user_id",
                    flat=True,
                )
            )
            .select_related(
                "department",
                "position",
                "organization",
            )
            .order_by(
                "first_name",
                "last_name",
                "username",
            )
            .distinct()
        )

        # ------------------------------------------------------------
        # İCAZƏTLƏR
        # ------------------------------------------------------------

        rows = (
            OrgReviewerPermission.objects
            .filter(
                organization=organization,
                can_review=True,
                user__in=users,
            )
        )

        permissions_by_user = {}

        for row in rows:

            permissions_by_user.setdefault(
                row.user_id,
                {}
            )[row.doc_type] = True

        # ------------------------------------------------------------
        # RESPONSE
        # ------------------------------------------------------------

        return Response({

            "organization": {
                "id": organization.id,
                "full_name": organization.full_name,
            },

            "doc_types": DOC_TYPES_PAYLOAD,

            "users": [
                _user_row(
                    user,
                    permissions_by_user,
                    self.doc_type_keys,
                )
                for user in users
            ],
        })

    # ------------------------------------------------------------------------
    # POST
    # ------------------------------------------------------------------------

    def post(self, request):

        organization_id = request.data.get(
            "organization"
        )

        if not organization_id:
            return Response(
                {
                    "detail": "organization parametri tələb olunur."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        organization = get_object_or_404(
            Organization,
            pk=organization_id
        )

        if not is_full_admin(request.user) and request.user.organization_id != organization.id:
            return Response({"detail": "Yalnız öz təşkilatınızı dəyişə bilərsiniz."}, status=403)

        serializer = PermissionToggleSerializer(
            data=request.data
        )

        serializer.is_valid(
            raise_exception=True
        )

        data = serializer.validated_data

        # ------------------------------------------------------------
        # USER
        # ------------------------------------------------------------

        target_user = get_object_or_404(
            User,
            pk=data["user"],
            organization=organization,
            is_active=True,
        )

        # ------------------------------------------------------------
        # İCAZƏTİ YARAT / DƏYİŞ
        # ------------------------------------------------------------

        OrgReviewerPermission.objects.update_or_create(

            organization=organization,

            user=target_user,

            doc_type=data["doc_type"],

            defaults={

                "can_review": data["value"],

                "granted_by": request.user,

            },
        )

        return Response({
            "detail": "Yadda saxlanıldı."
        })
# ============================================================================
# STAGE 1 + STAGE 2 PERMISSIONS
# ============================================================================

class Stage2PermissionsView(APIView):

    permission_classes = [
        IsStaffOrOrgAdmin
    ]

    doc_type_keys = [
        key for key, _ in APPROVAL_FLOW_DOC_TYPES
    ]

    # ------------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------------

    def get(self, request):

        user = request.user

        # ====================================================================
        # ORGANIZATION SCOPE
        # ====================================================================

        org_ids = scoped_organization_ids(user)

        organization_id = request.query_params.get(
            "organization"
        )

        # ====================================================================
        # ORGANIZATIONS
        # ====================================================================

        organizations = (
            Organization.objects
            .filter(
                is_active=True
            )
            .order_by(
                "full_name"
            )
        )

        # Nazirlik admini -> bütün təşkilatlar
        if org_ids is None:

            allowed_organizations = organizations

        # Qurum admini -> yalnız öz təşkilatı
        else:

            allowed_organizations = (
                organizations
                .filter(
                    id__in=org_ids
                )
            )

        # ====================================================================
        # SELECTED ORGANIZATION
        # ====================================================================

        selected_organization = None

        if organization_id:

            try:

                organization_id = int(
                    organization_id
                )

            except (
                TypeError,
                ValueError,
            ):

                return Response(
                    {
                        "detail": (
                            "organization düzgün "
                            "göndərilməyib."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            selected_organization = (
                allowed_organizations
                .filter(
                    id=organization_id
                )
                .first()
            )

            if not selected_organization:

                return Response(
                    {
                        "detail": (
                            "Bu təşkilata baxmaq "
                            "hüququnuz yoxdur."
                        )
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )

        # ====================================================================
        # STAGE 1
        # ====================================================================

        stage1_permissions = (
            OrgReviewerPermission.objects
            .filter(
                can_review=True
            )
            .select_related(
                "user",
                "organization",
            )
        )

        # Konkret təşkilat seçilibsə
        if selected_organization:

            stage1_permissions = (
                stage1_permissions
                .filter(
                    organization=selected_organization
                )
            )

        # Qurum admini üçün öz təşkilatı
        elif org_ids is not None:

            stage1_permissions = (
                stage1_permissions
                .filter(
                    organization_id__in=org_ids
                )
            )

        # ====================================================================
        # STAGE 1 USER IDS
        # ====================================================================

        stage1_user_ids = (
            stage1_permissions
            .values_list(
                "user_id",
                flat=True,
            )
            .distinct()
        )

        # ====================================================================
        # STAGE 1 USERS
        # ====================================================================

        stage1_users = (
            User.objects
            .filter(
                id__in=stage1_user_ids,
                is_active=True,
            )
            .select_related(
                "department",
                "position",
                "organization",
            )
            .order_by(
                "first_name",
                "last_name",
                "username",
            )
        )

        # ====================================================================
        # STAGE 1 PERMISSIONS MAP
        # ====================================================================

        stage1_permissions_by_user = {}

        for permission in stage1_permissions:

            stage1_permissions_by_user.setdefault(
                permission.user_id,
                {}
            )[permission.doc_type] = True

        # ====================================================================
        # STAGE 2
        # ====================================================================

        stage2_permissions = (
            ApproverPermission.objects
            .filter(
                can_approve=True
            )
            .select_related(
                "user",
            )
        )

        # Konkret təşkilat seçilibsə
        if selected_organization:

            stage2_permissions = (
                stage2_permissions
                .filter(
                    user__organization=selected_organization
                )
            )

        # Qurum admini üçün öz təşkilatı
        elif org_ids is not None:

            stage2_permissions = (
                stage2_permissions
                .filter(
                    user__organization_id__in=org_ids
                )
            )

        # ====================================================================
        # STAGE 2 USER IDS
        # ====================================================================

        stage2_user_ids = (
            stage2_permissions
            .values_list(
                "user_id",
                flat=True,
            )
            .distinct()
        )

        # ====================================================================
        # STAGE 2 USERS
        # ====================================================================

        stage2_users = (
            User.objects
            .filter(
                id__in=stage2_user_ids,
                is_active=True,
            )
            .select_related(
                "department",
                "position",
                "organization",
            )
            .order_by(
                "first_name",
                "last_name",
                "username",
            )
        )

        # ====================================================================
        # STAGE 2 PERMISSIONS MAP
        # ====================================================================

        stage2_permissions_by_user = {}

        for permission in stage2_permissions:

            stage2_permissions_by_user.setdefault(
                permission.user_id,
                {}
            )[permission.doc_type] = True

        # ====================================================================
        # RESPONSE
        # ====================================================================

        return Response({

            # ----------------------------------------------------------------
            # ORGANIZATIONS
            # ----------------------------------------------------------------

            "organizations": [

                {
                    "id": organization.id,
                    "full_name": organization.full_name,
                }

                for organization in allowed_organizations
            ],

            # ----------------------------------------------------------------
            # SELECTED ORGANIZATION
            # ----------------------------------------------------------------

            "selected_organization": (

                {
                    "id": selected_organization.id,
                    "full_name": (
                        selected_organization.full_name
                    ),
                }

                if selected_organization
                else None
            ),

            # ----------------------------------------------------------------
            # DOCUMENT TYPES
            # ----------------------------------------------------------------

            "doc_types": DOC_TYPES_PAYLOAD,

            # ----------------------------------------------------------------
            # STAGE 1
            # ----------------------------------------------------------------

            "stage1_users": [

                _user_row(
                    user,
                    stage1_permissions_by_user,
                    self.doc_type_keys,
                )

                for user in stage1_users
            ],

            # ----------------------------------------------------------------
            # STAGE 2
            # ----------------------------------------------------------------

            "stage2_users": [

                _user_row(
                    user,
                    stage2_permissions_by_user,
                    self.doc_type_keys,
                )

                for user in stage2_users
            ],
        })

    # ------------------------------------------------------------------------
    # POST
    # ------------------------------------------------------------------------

    def post(self, request):

        serializer = PermissionToggleSerializer(
            data=request.data
        )

        serializer.is_valid(
            raise_exception=True
        )

        data = serializer.validated_data

        target_user = get_object_or_404(
            User.objects.select_related(
                "organization"
            ),
            pk=data["user"],
            is_active=True,
        )

        # ====================================================================
        # ORGANIZATION SCOPE
        # ====================================================================

        org_ids = scoped_organization_ids(
            request.user
        )

        if (
            org_ids is not None
            and target_user.organization_id not in org_ids
        ):

            return Response(
                {
                    "detail": (
                        "Bu istifadəçi üçün "
                        "icazə verə bilməzsiniz."
                    )
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        # ====================================================================
        # SAVE STAGE 2 PERMISSION
        # ====================================================================

        ApproverPermission.objects.update_or_create(

            user=target_user,

            doc_type=data["doc_type"],

            defaults={
                "can_approve": data["value"],
                "granted_by": request.user,
            },
        )

        return Response({
            "detail": "Yadda saxlanıldı."
        })
# ============================================================================
# APPROVERS LIST
# ============================================================================

class ApproversListView(APIView):
    """
    Verilmiş sənəd kateqoriyası üzrə
    2-ci mərhələ təsdiq hüququ olan istifadəçilər.
    """

    permission_classes = [
        permissions.IsAuthenticated
    ]

    def get(self, request):
        doc_type = request.query_params.get(
            "doc_type"
        )

        if doc_type not in dict(DOC_TYPES):
            return Response(
                {
                    "detail": (
                        "doc_type düzgün göndərilməyib."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # --------------------------------------------------------------------
        # APPROVER IDS
        # --------------------------------------------------------------------

        user_ids = (
            ApproverPermission.objects
            .filter(
                doc_type=doc_type,
                can_approve=True,
            )
            .values_list(
                "user_id",
                flat=True,
            )
        )

        # --------------------------------------------------------------------
        # USERS
        # --------------------------------------------------------------------

        users = (
            User.objects
            .filter(
                id__in=user_ids,
                is_active=True,
            )
            .select_related(
                "department",
                "position",
            )
            .order_by(
                "first_name",
                "last_name",
            )
        )

        # --------------------------------------------------------------------
        # RESPONSE
        # --------------------------------------------------------------------

        return Response([

            {
                "id": user.id,

                "full_name": (
                        f"{user.first_name} "
                        f"{user.last_name}".strip()
                        or user.username
                ),

                "department": (
                    user.department.name
                    if user.department
                    else ""
                ),

                "position": (
                    user.position.name
                    if user.position
                    else ""
                ),
            }

            for user in users
        ])


# ============================================================================
# ELIGIBLE MSN USERS
# ============================================================================

def _serialize_users(users):
    return [
        {
            "id": u.id,
            "full_name": f"{u.first_name} {u.last_name}".strip() or u.username,
            "department": u.department.name if u.department else "",
            "position": u.position.name if u.position else "",
        }
        for u in users
    ]


def _signer_candidates():
    """Sənədi imzalaya biləcək şəxslər - yalnız rəhbərlik (bax licenses/signers.py)."""
    from licenses.signers import signer_candidates
    return signer_candidates()


def _approver_users(doc_type):
    from licenses.signers import serialize_signer
    ids = ApproverPermission.objects.filter(doc_type=doc_type, can_approve=True).values_list("user_id", flat=True)
    qs = User.objects.filter(id__in=ids, is_active=True).select_related("department", "position") \
        .order_by("first_name", "last_name")
    return [serialize_signer(u) for u in qs]


def _eligible_msn_users(doc_type):
    approver_ids = (
        ApproverPermission.objects
        .filter(
            doc_type=doc_type,
            can_approve=True,
        )
        .values_list(
            "user_id",
            flat=True,
        )
    )

    users = (
        User.objects
        .filter(
            Q(id__in=approver_ids)
            | Q(is_staff=True)
            | Q(is_superuser=True),

            is_active=True,
        )
        .select_related(
            "department",
            "position",
        )
        .order_by(
            "first_name",
            "last_name",
        )
    )

    return [

        {
            "id": user.id,

            "full_name": (
                    f"{user.first_name} "
                    f"{user.last_name}".strip()
                    or user.username
            ),

            "department": (
                user.department.name
                if user.department
                else ""
            ),

            "position": (
                user.position.name
                if user.position
                else ""
            ),

        }

        for user in users
    ]


# ============================================================================
# STAGE 1 ORGANIZATION USERS
# ============================================================================

class Stage1OrganizationUsersView(APIView):
    permission_classes = (
        permissions.IsAuthenticated,
    )

    def get(self, request):

        doc_type = request.query_params.get(
            "doc_type"
        )

        if not doc_type:
            return Response(
                {
                    "detail": "doc_type tələb olunur."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # --------------------------------------------------------------------
        # WORKFLOW CONFIG
        # --------------------------------------------------------------------

        try:

            config = (
                DocumentWorkflowConfig.objects
                .get(
                    doc_type=doc_type
                )
            )

        except DocumentWorkflowConfig.DoesNotExist:

            config = None

        # --------------------------------------------------------------------
        # ORGANIZATIONS
        # --------------------------------------------------------------------

        organizations = (
            Organization.objects
            .filter(
                is_active=True
            )
            .exclude(
                code=Organization.CODE_MSN
            )
            .order_by(
                "full_name"
            )
        )

        result = []

        # --------------------------------------------------------------------
        # LOOP ORGANIZATIONS
        # --------------------------------------------------------------------

        for organization in organizations:

            # ----------------------------------------------------------------
            # USERS
            # ----------------------------------------------------------------

            users = (
                User.objects
                .filter(
                    organization=organization,
                    is_active=True,
                )
                .select_related(
                    "department",
                    "position",
                )
            )

            # ----------------------------------------------------------------
            # REVIEWER IDS
            # ----------------------------------------------------------------

            approver_ids = (
                OrgReviewerPermission.objects
                .filter(
                    doc_type=doc_type,
                    can_review=True,
                    organization=organization,
                    user__organization=organization,
                )
                .values_list(
                    "user_id",
                    flat=True,
                )
            )

            # ----------------------------------------------------------------
            # ADMIN + APPROVERS
            # ----------------------------------------------------------------

            users = (
                users
                .filter(
                    Q(is_org_admin=True)
                    | Q(id__in=approver_ids)
                )
                .distinct()
            )

            # ----------------------------------------------------------------
            # USERS DATA
            # ----------------------------------------------------------------

            users_data = []

            for user in users:
                users_data.append({

                    "id": user.id,

                    "full_name": (
                            f"{user.first_name} "
                            f"{user.last_name}".strip()
                            or user.username
                    ),

                    "username": user.username,

                    "is_org_admin": user.is_org_admin,

                    "department": (
                        user.department.name
                        if user.department
                        else ""
                    ),

                    "position": (
                        user.position.name
                        if user.position
                        else ""
                    ),
                })

            # ----------------------------------------------------------------
            # ORGANIZATION CONFIG
            # ----------------------------------------------------------------

            organization_config = (

                OrganizationStage1Approver.objects
                .filter(
                    workflow_config=config,
                    organization=organization,
                )
                .first()

                if config

                else None
            )

            # ----------------------------------------------------------------
            # SELECTED USERS
            # ----------------------------------------------------------------

            selected_user_ids = []

            if organization_config:
                selected_user_ids = list(
                    organization_config.users
                    .values_list(
                        "id",
                        flat=True,
                    )
                )

            # ----------------------------------------------------------------
            # RESULT
            # ----------------------------------------------------------------

            result.append({

                "organization_id": organization.id,

                "organization_name": (
                    organization.full_name
                ),

                "users": users_data,

                "selected_user_ids": (
                    selected_user_ids
                ),
            })

        return Response(result)


# ============================================================================
# WORKFLOW CONFIG
# ============================================================================

class WorkflowConfigView(APIView):
    permission_classes = [
        permissions.IsAdminUser
    ]

    # ------------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------------

    def get(self, request):

        configs_by_type = {
            config.doc_type: config
            for config in (
                DocumentWorkflowConfig.objects.all()
            )
        }

        rows = []
        signer_candidates = _signer_candidates()

        for key, label in APPROVAL_FLOW_DOC_TYPES:
            config = configs_by_type.get(
                key
            )

            rows.append({

                "doc_type": key,

                "label": label,

                "stage1_mode": (
                    config.stage1_mode
                    if config
                    else "qurum"
                ),

                "stage1_user": (
                    config.stage1_user_id
                    if config
                    else None
                ),

                "stage2_enabled": (
                    config.stage2_enabled
                    if config
                    else True
                ),

                "stage2_user": (
                    config.stage2_user_id
                    if config
                    else None
                ),

                "signer_user": (
                    config.signer_user_id
                    if config
                    else None
                ),

                "eligible_users": (
                    _eligible_msn_users(key)
                ),

                "signer_candidates": signer_candidates,

                # Təsdiq mərhələsi: bu sənəd növü üzrə təsdiq hüququ olan istifadəçilər
                "approver_users": _approver_users(key),
            })

        return Response(rows)

    # ------------------------------------------------------------------------
    # PUT
    # ------------------------------------------------------------------------

    def put(self, request):

        serializer = WorkflowConfigUpdateSerializer(
            data=request.data
        )

        serializer.is_valid(
            raise_exception=True
        )

        data = serializer.validated_data

        existing = (
            DocumentWorkflowConfig.objects
            .filter(
                doc_type=data["doc_type"]
            )
            .first()
        )

        # --------------------------------------------------------------------
        # STAGE 2 ENABLED
        # --------------------------------------------------------------------

        if "stage2_enabled" in request.data:

            stage2_enabled = data[
                "stage2_enabled"
            ]

        else:

            stage2_enabled = (
                existing.stage2_enabled
                if existing
                else True
            )

        # --------------------------------------------------------------------
        # STAGE 2 USER
        # --------------------------------------------------------------------

        if "stage2_user" in request.data:

            stage2_user_id = data.get(
                "stage2_user"
            )

        else:

            stage2_user_id = (
                existing.stage2_user_id
                if existing
                else None
            )

        # --------------------------------------------------------------------
        # SIGNER USER
        # --------------------------------------------------------------------

        if "signer_user" in request.data:

            signer_user_id = data.get(
                "signer_user"
            )

        else:

            signer_user_id = (
                existing.signer_user_id
                if existing
                else None
            )

        # --------------------------------------------------------------------
        # ELIGIBLE USERS
        # --------------------------------------------------------------------

        eligible_ids = set(
            User.objects
            .filter(
                id__in=(
                    ApproverPermission.objects
                    .filter(
                        doc_type=data["doc_type"],
                        can_approve=True,
                    )
                    .values_list(
                        "user_id",
                        flat=True,
                    )
                )
            )
            .values_list(
                "id",
                flat=True,
            )
        )

        # --------------------------------------------------------------------
        # STAGE 1 MSN
        # --------------------------------------------------------------------

        if (
                data["stage1_mode"] == "msn"
                and data.get("stage1_user")
                not in eligible_ids
        ):
            return Response(
                {
                    "detail": (
                        "Seçilən istifadəçinin "
                        "bu kateqoriya üzrə "
                        "təsdiq və yoxlama "
                        "icazəsi yoxdur."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # --------------------------------------------------------------------
        # STAGE 2 USER
        # --------------------------------------------------------------------

        if (
                stage2_enabled
                and stage2_user_id is not None
                and stage2_user_id not in eligible_ids
        ):
            return Response(
                {
                    "detail": (
                        "Seçilən istifadəçinin "
                        "bu kateqoriya üzrə "
                        "təsdiq və yoxlama "
                        "icazəsi yoxdur."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # --------------------------------------------------------------------
        # SIGNER USER
        # --------------------------------------------------------------------

        # İmzalayan şəxs yalnız rəhbərlikdən seçilə bilər (dəyişdirilməyibsə köhnə seçim qalır).
        signer_ok_ids = {u["id"] for u in _signer_candidates()}
        if existing and existing.signer_user_id:
            signer_ok_ids.add(existing.signer_user_id)
        if signer_user_id is not None and signer_user_id not in signer_ok_ids:
            return Response(
                {"detail": "İmzalayan şəxs yalnız imza hüququ olan MSN istifadəçisi ola bilər."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # --------------------------------------------------------------------
        # SAVE CONFIG
        # --------------------------------------------------------------------

        config, created = (
            DocumentWorkflowConfig.objects
            .update_or_create(

                doc_type=data["doc_type"],

                defaults={

                    "stage1_mode": (
                        data["stage1_mode"]
                    ),

                    "stage1_user_id": (

                        data.get("stage1_user")

                        if data["stage1_mode"] == "msn"

                        else None
                    ),

                    "stage2_enabled": (
                        stage2_enabled
                    ),

                    "stage2_user_id": (
                        stage2_user_id
                    ),

                    "signer_user_id": (
                        signer_user_id
                    ),

                    "updated_by": (
                        request.user
                    ),
                },
            )
        )

        # --------------------------------------------------------------------
        # STAGE 1 - QURUM
        # --------------------------------------------------------------------

        if data["stage1_mode"] == "qurum":

            organization_rows = data.get(
                "organization_stage1_approvers",
                []
            )

            for row in organization_rows:
                organization_id = row.get(
                    "organization_id"
                )

                user_ids = row.get(
                    "user_ids",
                    []
                )

                organization_config, _ = (
                    OrganizationStage1Approver.objects
                    .get_or_create(

                        workflow_config=config,

                        organization_id=(
                            organization_id
                        ),
                    )
                )

                organization_config.users.set(
                    user_ids
                )

                organization_config.updated_by = (
                    request.user
                )

                organization_config.save(
                    update_fields=[
                        "updated_by",
                        "updated_at",
                    ]
                )

        # --------------------------------------------------------------------
        # STAGE 1 - MSN
        # --------------------------------------------------------------------

        else:

            OrganizationStage1Approver.objects.filter(
                workflow_config=config
            ).delete()

        # --------------------------------------------------------------------
        # RESPONSE
        # --------------------------------------------------------------------

        return Response({

            "doc_type": config.doc_type,

            "stage1_mode": (
                config.stage1_mode
            ),

            "stage1_user": (
                config.stage1_user_id
            ),

            "stage2_enabled": (
                config.stage2_enabled
            ),

            "stage2_user": (
                config.stage2_user_id
            ),

            "signer_user": (
                config.signer_user_id
            ),
        })


# ============================================================================
# ORGANIZATION STAGE 2 SETTINGS
# ============================================================================

class OrgStage2SettingsView(APIView):
    permission_classes = [
        permissions.IsAuthenticated
    ]

    # ------------------------------------------------------------------------
    # GET
    # ------------------------------------------------------------------------

    def get(self, request):

        organization, error = (
            _resolve_organization_for_org_admin_screen(
                request
            )
        )

        if error:
            return error

        rows = (
            OrgStage2Setting.objects
            .filter(
                organization=organization,
                skip_stage2=True,
            )
        )

        settings_map = {
            row.doc_type: True
            for row in rows
        }

        return Response({

            "organization": {

                "id": organization.id,

                "full_name": (
                    organization.full_name
                ),
            },

            "doc_types": DOC_TYPES_PAYLOAD,

            "settings": settings_map,
        })

    # ------------------------------------------------------------------------
    # POST
    # ------------------------------------------------------------------------

    def post(self, request):

        organization, error = (
            _resolve_organization_for_org_admin_screen(
                request
            )
        )

        if error:
            return error

        serializer = (
            OrgStage2SettingToggleSerializer(
                data=request.data
            )
        )

        serializer.is_valid(
            raise_exception=True
        )

        data = serializer.validated_data

        OrgStage2Setting.objects.update_or_create(

            organization=organization,

            doc_type=data["doc_type"],

            defaults={

                "skip_stage2": (
                    data["skip_stage2"]
                ),

                "updated_by": (
                    request.user
                ),
            },
        )

        return Response({
            "detail": "Yadda saxlanıldı."
        })


# ============================================================================
# NOTIFICATIONS
# ============================================================================

class NotificationListView(APIView):
    permission_classes = [
        permissions.IsAuthenticated
    ]

    def get(self, request):

        qs = Notification.objects.filter(
            recipient=request.user
        )

        # --------------------------------------------------------------------
        # UNREAD FILTER
        # --------------------------------------------------------------------

        if str(
                request.query_params.get(
                    "unread",
                    ""
                )
        ).lower() in (
                "1",
                "true",
                "yes",
        ):
            qs = qs.filter(
                is_read=False
            )

        # --------------------------------------------------------------------
        # UNREAD COUNT
        # --------------------------------------------------------------------

        unread_count = (
            Notification.objects
            .filter(
                recipient=request.user,
                is_read=False,
            )
            .count()
        )

        # --------------------------------------------------------------------
        # PAGINATION
        # --------------------------------------------------------------------

        try:

            page = max(
                1,
                int(
                    request.query_params.get(
                        "page",
                        1
                    )
                )
            )

            page_size = min(
                100,
                max(
                    1,
                    int(
                        request.query_params.get(
                            "page_size",
                            50
                        )
                    )
                )
            )

        except (
                TypeError,
                ValueError,
        ):

            page = 1
            page_size = 50

        # --------------------------------------------------------------------
        # TOTAL
        # --------------------------------------------------------------------

        total = qs.count()

        start = (
                        page - 1
                ) * page_size

        page_qs = qs[
            start:start + page_size
        ]

        # --------------------------------------------------------------------
        # RESPONSE
        # --------------------------------------------------------------------

        return Response({

            "unread_count": unread_count,

            "count": total,

            "page": page,

            "page_size": page_size,

            "has_next": (
                    start + page_size < total
            ),

            "results": NotificationSerializer(
                page_qs,
                many=True
            ).data,
        })


# ============================================================================
# NOTIFICATION MARK READ
# ============================================================================

class NotificationMarkReadView(APIView):
    permission_classes = [
        permissions.IsAuthenticated
    ]

    def post(self, request, pk=None):
        # --------------------------------------------------------------------
        # READ ALL
        # --------------------------------------------------------------------

        if pk in (
                None,
                0,
                "0",
        ):
            (
                Notification.objects
                .filter(
                    recipient=request.user,
                    is_read=False,
                )
                .update(
                    is_read=True
                )
            )

            return Response({
                "detail": (
                    "Bütün bildirişlər "
                    "oxunmuş kimi işarələndi."
                )
            })

        # --------------------------------------------------------------------
        # SINGLE
        # --------------------------------------------------------------------

        notification = get_object_or_404(
            Notification,
            pk=pk,
            recipient=request.user,
        )

        notification.is_read = True

        notification.save(
            update_fields=[
                "is_read"
            ]
        )

        return Response({
            "detail": (
                "Oxunmuş kimi işarələndi."
            )
        })
