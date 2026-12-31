from collections import deque
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db import models, transaction
from django.db.models import (
    Avg,
    CharField,
    DecimalField,
    ExpressionWrapper,
    F,
    FloatField,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
)
from django.db.models.functions import Cast, Coalesce, TruncMonth
from django.utils import timezone
from django_filters import rest_framework as filters
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotAuthenticated, ValidationError
from rest_framework.filters import SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import (
    BOM,
    BatchInventory,
    BatchInventoryLog,
    BatchQCRecord,
    BOMLog,
    CompanyBankAccount,
    CompanyBankAccountLog,
    CustomerOrder,
    CustomerOrderLog,
    CustomerQuotation,
    CustomerQuotationItem,
    CustomerQuotationLog,
    DeliveryNote,
    DeliveryNoteLog,
    Ingredient,
    Material,
    MaterialIngredient,
    MaterialLog,
    MaterialProvider,
    MaterialProviderPrice,
    MaterialProviderQuotation,
    MaterialRequirementPlan,
    MaterialRequirementPlanLog,
    MaterialShortageItem,
    MaterialShortageList,
    MiscTransactionRecord,
    MiscTransactionRecordLog,
    NutritionSnapshot,
    NutritionSnapshotLog,
    PackageOrder,
    PackageOrderLog,
    PaymentRecord,
    PaymentRecordLog,
    PaymentWriteOff,
    ProductionLog,
    ProductionOrder,
    ProductionOrderMergeGroup,
    ProductionOrderMergeGroupLog,
    ProductionOrderMergeMember,
    ProductPackageOrderRelation,
    ProductPackageOrderRelationLog,
    ProductProfile,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseInvoiceLog,
    PurchaseRequisition,
    PurchaseRequisitionItem,
    PurchaseRequisitionLog,
    Vendor,
    VendorLog,
)
from .permissions import IsRDOrReadOnly
from .serializers import (
    BatchInventorySerializer,
    BatchQCRecordSerializer,
    BOMMaterialDropdownSerializer,
    BOMSerializer,
    CompanyBankAccountSerializer,
    CompanyBankAccountWriteSerializer,
    CustomerOrderSerializer,
    CustomerQuotationSerializer,
    DeliveryNoteSerializer,
    IngredientSerializer,
    MaterialProviderQuotationSerializer,
    MaterialProviderSerializer,
    MaterialRequirementPlanSerializer,
    MaterialSerializer,
    MaterialShortageListSerializer,
    MiscTransactionRecordSerializer,
    NutritionSnapshotSerializer,
    PackageOrderSerializer,
    PaymentRecordSerializer,
    ProductionOrderMergeGroupSerializer,
    ProductionOrderSerializer,
    ProductPackageOrderRelationSerializer,
    ProductProfileSerializer,
    PurchaseInvoiceSerializer,
    PurchaseRequisitionSerializer,
    VendorSerializer,
)
from .services import TFDALoopUpService, UtilsFuncService


class CRUDAuditMixin:
    LOG_MODEL_MAP = {
        Material: (MaterialLog, "material"),
        Vendor: (VendorLog, "vendor"),
        BOM: (BOMLog, "bom"),
        MaterialRequirementPlan: (MaterialRequirementPlanLog, "mrp_plan"),
        BatchInventory: (BatchInventoryLog, "batch_inventory"),
        ProductionOrder: (ProductionLog, "production_order"),
        ProductionOrderMergeGroup: (ProductionOrderMergeGroupLog, "merge_group"),
        PurchaseRequisition: (PurchaseRequisitionLog, "purchase_requisition"),
        DeliveryNote: (DeliveryNoteLog, "delivery_notes"),
        CustomerOrder: (CustomerOrderLog, "customer_order"),
        CustomerQuotation: (CustomerQuotationLog, "quotation"),
        MiscTransactionRecord: (MiscTransactionRecordLog, "transaction_record"),
        PaymentRecord: (PaymentRecordLog, "payment_record"),
        PackageOrder: (PackageOrderLog, "package_order"),
        NutritionSnapshot: (NutritionSnapshotLog, "snapshot"),
        ProductPackageOrderRelation: (ProductPackageOrderRelationLog, "relation"),
        PurchaseInvoice: (PurchaseInvoiceLog, "invoice"),
        CompanyBankAccount: (CompanyBankAccountLog, "bank_account"),
    }

    def _format_user_name(self, user):
        return f"{user.last_name}{user.first_name}".strip() or user.username

    def record_merge_audit(self, user, group, orders, action, extra_note=""):
        full_username = self._format_user_name(user)
        order_list = list(orders or [])
        order_numbers = ", ".join(o.order_number or f"#{o.id}" for o in order_list)
        suffix = f"（{extra_note}）" if extra_note else ""

        action_map = {
            "MERGE": f"{full_username} 建立了合併單 #{group.id}，納入生產單：{order_numbers}{suffix}",
            "ADD_MEMBER": f"{full_username} 將生產單 {order_numbers} 加入合併單 #{group.id}{suffix}",
            "REMOVE_MEMBER": f"{full_username} 從 #{group.id} 移除生產單：{order_numbers}{suffix}",
            "DISSOLVE": f"{full_username} 刪除 #{group.id}（原成員：{order_numbers}）{suffix}",
        }
        detail = action_map.get(
            action,
            f"{full_username} 更新了合併群組 #{group.id}（成員：{order_numbers}）{suffix}",
        )

        self._record_db_log(group, user, detail)
        for po in order_list:
            self._record_db_log(po, user, detail)

    def get_valid_user(self):
        """獲取並驗證當前使用者"""
        user = self.request.user
        if user and user.is_authenticated:
            return user

        raise NotAuthenticated("無法識別使用者身分，拒絕操作。")

    def _get_field_display_value(self, instance, field, value):
        if value is None or value == "":
            return "空值"

        if isinstance(value, bool):
            return "是" if value else "否"

        if isinstance(field, models.ForeignKey) or hasattr(value, "pk"):
            return str(value)

        if getattr(field, "choices", None):
            choice_dict = dict(field.choices)
            return str(choice_dict.get(value, value))

        return str(value)

    def _record_db_log(self, instance, user, action_detail):
        model_class = type(instance)

        if model_class in self.LOG_MODEL_MAP:
            LogModel, fk_field_name = self.LOG_MODEL_MAP[model_class]

            log_data = {
                fk_field_name: instance,
                "user": user,
                "action_detail": action_detail,
            }
            LogModel.objects.create(**log_data)

    def perform_create(self, serializer):
        user = self.get_valid_user()
        full_username = self._format_user_name(user)

        save_kwargs = {}
        if hasattr(serializer.Meta.model, "created_by"):
            save_kwargs["created_by"] = user

        instance = serializer.save(**save_kwargs)
        model_name = instance.__class__.__name__
        action_detail = ""

        if model_name == "MaterialRequirementPlan":
            action_detail = f"{full_username} 建立了物料需求單 #{instance.mrp_id}"

        elif model_name == "Vendor":
            action_detail = f"{full_username} 建立了客戶資料 {instance.name}"

        elif model_name == "ProductionOrder":
            action_detail = f"{full_username} 建立了生產單 #{instance.order_number}"

        elif model_name == "DeliveryNote":
            action_detail = f"{full_username} 建立了銷貨單 #{instance.note_number}"

        elif model_name == "CustomerOrder":
            action_detail = f"{full_username} 建立了客戶訂單 #{instance.order_number}"

        elif model_name == "PurchaseRequisition":
            action_detail = f"{full_username} 建立了請購單 #{instance.id}"

        elif model_name == "Material":
            action_detail = (
                f"{full_username} 建立了物料 {instance.name} #{instance.code}"
            )

        elif model_name == "BatchInventory":
            action_detail = f"{full_username} 建立了批號庫存 {instance.material.name} #{instance.batch_number}"

        elif model_name == "BOM":
            action_detail = f"{full_username} 建立了配方 ({instance.parent.name} #{instance.parent.code} -> {instance.child.name} #{instance.child.code})"

        elif model_name == "CustomerQuotation":
            action_detail = f"{full_username} 建立了報價單 #{instance.quotation_number} (客戶: {instance.customer.name})"

        elif model_name == "PackageOrder":
            action_detail = f"{full_username} 建立了包裝單 #{instance.order_number}"

        elif model_name == "NutritionSnapshot":
            action_detail = f"{full_username} 建立了營養標籤快照版本 {instance.version_num} (物料: {instance.material.code})"

        elif model_name == "PurchaseInvoice":
            action_detail = f"{full_username} 建立了進貨發票 {instance.invoice_number}"

        elif model_name == "CompanyBankAccount":
            action_detail = (
                f"{full_username} 建立了公司銀行帳戶 "
                f"{instance.bank_name} ({instance.bank_code}-{instance.branch_code}) "
                f"{instance.account_number}"
            )
        else:
            action_detail = f"{full_username} 建立了此筆資料 (ID: {instance.pk})"

        self._record_db_log(instance, user, action_detail)

    def perform_update(self, serializer):
        user = self.get_valid_user()
        old_instance = serializer.instance
        full_username = self._format_user_name(user)

        changes = []
        for field_name, new_val in serializer.validated_data.items():
            if field_name in ["updated_at", "updated_by", "created_at", "created_by"]:
                continue

            try:
                field = old_instance._meta.get_field(field_name)
                old_val = getattr(old_instance, field_name)
                verbose_name = getattr(field, "verbose_name", field_name)

                if isinstance(field, models.JSONField) or isinstance(
                    old_val, (dict, list)
                ):
                    json_diffs = self.get_json_diff(old_val or {}, new_val or {})
                    if json_diffs:
                        for diff in json_diffs:
                            changes.append(
                                f"修改 ID {old_instance.pk} 的 {verbose_name}，{diff}"
                            )
                    continue

                if old_val != new_val:
                    old_display = self._get_field_display_value(
                        old_instance, field, old_val
                    )
                    new_display = self._get_field_display_value(
                        old_instance, field, new_val
                    )

                    changes.append(
                        f"修改 ID {old_instance.pk} 的 {verbose_name}，把 '{old_display}' 改成 '{new_display}'"
                    )
            except Exception:
                pass

        save_kwargs = {}
        if hasattr(serializer.Meta.model, "updated_by"):
            save_kwargs["updated_by"] = user

        instance = serializer.save(**save_kwargs)

        if changes:
            action_detail = f"{full_username} " + "；".join(changes)
            self._record_db_log(instance, user, action_detail)

    def perform_destroy(self, instance):
        user = self.get_valid_user()
        full_username = self._format_user_name(user)
        model_name = instance.__class__.__name__
        action_detail = ""

        if model_name == "Vendor":
            instance.is_deleted = True
            instance.save(update_fields=["is_deleted"])
            action_detail = f"{full_username} 刪除了客戶資料 {instance.name}"

        elif model_name == "MaterialRequirementPlan":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            instance.__class__.objects.filter(parent_id=instance.mrp_id).update(
                is_active=False
            )
            action_detail = f"{full_username} 刪除了物料需求單 #{instance.mrp_id}"

        elif model_name == "ProductionOrder":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 刪除了生產單 #{instance.order_number}"

        elif model_name == "DeliveryNote":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 刪除了銷貨單 #{instance.note_number}"

        elif model_name == "CustomerOrder":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 刪除了客戶訂單 #{instance.order_number}"

        elif model_name == "PurchaseRequisition":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            instance.items.update(is_active=False)
            action_detail = f"{full_username} 刪除了請購單 #{instance.id}"

        elif model_name == "Material":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = (
                f"{full_username} 停用了物料 {instance.name} #{instance.code}"
            )

        elif model_name == "BatchInventory":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 停用了批號庫存 {instance.material.name} #{instance.batch_number}"

        elif model_name == "BOM":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 停用了配方 ({instance.parent.name} #{instance.parent.code} -> {instance.child.name} #{instance.child.code})"

        elif model_name == "PackageOrder":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 刪除了包裝單 #{instance.order_number}"

        elif model_name == "CustomerQuotation":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            instance.items.update(is_active=False)
            action_detail = f"{full_username} 刪除了報價單 #{instance.quotation_number}"

        elif model_name == "NutritionSnapshot":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = (
                f"{full_username} 停用了營養標籤快照版本 {instance.version_num}"
            )

        elif model_name == "PurchaseInvoice":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = (
                f"{full_username} 刪除/作廢了進貨發票 {instance.invoice_number}"
            )
        elif model_name == "MiscTransactionRecord":
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            action_detail = f"{full_username} 刪除雜項 {instance.id}"

        elif model_name == "CompanyBankAccount":
            instance.is_active = False
            update_fields = ["is_active"]
            if instance.is_default:
                instance.is_default = False
                update_fields.append("is_default")
            instance.save(update_fields=update_fields)
            action_detail = (
                f"{full_username} 停用了公司銀行帳戶 "
                f"{instance.bank_name} ({instance.bank_code}-{instance.branch_code}) "
                f"{instance.account_number}"
            )

        else:
            action_detail = f"{full_username} 停用此筆資料 (ID: {instance.pk})"

        if user and action_detail:
            self._record_db_log(instance, user, action_detail)

    # 🌟 修正：移除遞迴 Path 的追蹤，只比對值的變化
    def get_json_diff(self, old_obj, new_obj):
        local_changes = []

        if isinstance(old_obj, dict) and isinstance(new_obj, dict):
            all_keys = set(old_obj.keys()).union(set(new_obj.keys()))
            for k in all_keys:
                if k not in old_obj:
                    local_changes.append(f"新增了 '{new_obj[k]}'")
                elif k not in new_obj:
                    local_changes.append(f"移除了 '{old_obj[k]}'")
                else:
                    local_changes.extend(self.get_json_diff(old_obj[k], new_obj[k]))

        elif isinstance(old_obj, list) and isinstance(new_obj, list):
            max_len = max(len(old_obj), len(new_obj))
            for i in range(max_len):
                if i >= len(old_obj):
                    local_changes.append(f"新增了 '{new_obj[i]}'")
                elif i >= len(new_obj):
                    local_changes.append(f"移除了 '{old_obj[i]}'")
                else:
                    local_changes.extend(self.get_json_diff(old_obj[i], new_obj[i]))

        else:
            # 只有當值真的不同時才記錄，避免紀錄空的字串與 None 等價的變化
            if str(old_obj or "") != str(new_obj or ""):
                local_changes.append(f"把 '{old_obj}' 改成 '{new_obj}'")

        return local_changes


class ProductionOrderViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = ProductionOrder.objects.filter(is_active=True).order_by("-created_at")
    serializer_class = ProductionOrderSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        today = timezone.now().date()
        active_snapshots_prefetch = Prefetch(
            "product__nutrition_snapshots",
            queryset=NutritionSnapshot.objects.filter(
                Q(valid_until__isnull=True) | Q(valid_until__gte=today),
                Q(valid_from__isnull=False) & Q(valid_from__lte=today),
                is_active=True,
                status="APPROVED",
            ).order_by("-created_at"),
        )
        return (
            ProductionOrder.objects.filter(is_active=True)
            .order_by("-created_at")
            .select_related("product", "created_by")
            .prefetch_related(active_snapshots_prefetch)
        )

    @action(detail=False, methods=["post"], url_path="merge")
    @transaction.atomic
    def merge_orders(self, request):
        """將多張同 PRODUCT 的生產單綁定到同一個合併群組"""
        user = self.get_valid_user()
        raw_ids = request.data.get("production_order_ids") or []
        if not isinstance(raw_ids, list) or len(raw_ids) < 2:
            raise ValidationError("併單至少需要選擇兩張生產單。")

        order_ids = []
        for raw_id in raw_ids:
            try:
                order_ids.append(int(raw_id))
            except (ValueError, TypeError):
                raise ValidationError(f"無效的生產單 ID：{raw_id}")

        orders = list(
            ProductionOrder.objects.select_for_update()
            .select_related("product")
            .filter(id__in=order_ids, is_active=True)
        )
        if len(orders) != len(set(order_ids)):
            raise ValidationError("部分生產單不存在或已停用，無法併單。")

        product_ids = {o.product_id for o in orders}
        if len(product_ids) > 1:
            raise ValidationError("併單只能選擇相同產品的生產單。")

        for o in orders:
            if not o.product or o.product.type != "PRODUCT":
                raise ValidationError(
                    f"生產單 {o.order_number} 的產品類型不是 PRODUCT，無法併單。"
                )

        # 若已有成員落在某個啟用群組，沿用該群組並補齊其餘成員
        existing_member = (
            ProductionOrderMergeMember.objects.select_related("group")
            .filter(
                production_order_id__in=order_ids,
                is_active=True,
                group__is_active=True,
            )
            .first()
        )
        group = (
            existing_member.group
            if existing_member
            else ProductionOrderMergeGroup.objects.create(is_active=True)
        )

        existing_map = {
            m.production_order_id: m
            for m in ProductionOrderMergeMember.objects.filter(
                group=group, production_order_id__in=order_ids
            )
        }
        for order in orders:
            member = existing_map.get(order.id)
            if member:
                if not member.is_active:
                    member.is_active = True
                    member.save(update_fields=["is_active"])
            else:
                ProductionOrderMergeMember.objects.create(
                    group=group, production_order=order, is_active=True
                )

        full_username = f"{user.last_name}{user.first_name}".strip() or user.username
        merged_numbers = ", ".join(o.order_number or f"#{o.id}" for o in orders)
        for order in orders:
            self._record_db_log(
                order,
                user,
                f"{full_username} 將生產單 {order.order_number} 加入合併群組 #{group.id}（成員：{merged_numbers}）",
            )

        group = (
            ProductionOrderMergeGroup.objects.prefetch_related(
                "members__production_order__product"
            )
            .filter(pk=group.pk)
            .first()
        )
        return Response(
            ProductionOrderMergeGroupSerializer(group).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=["get"], url_path="progress_report")
    def progress_report(self, request):
        """
        產出生產單進度報表（對應每月報表與截圖格式）
        預設抓取過去一個月
        """
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")

        queryset = self.get_queryset()

        if not start_date and not end_date:
            today = timezone.now().date()
            start_date = (today - timedelta(days=30)).strftime("%Y-%m-%d")
            end_date = today.strftime("%Y-%m-%d")

        if start_date:
            queryset = queryset.filter(created_at__date__gte=start_date)
        if end_date:
            queryset = queryset.filter(created_at__date__lte=end_date)

        queryset = queryset.filter(parent_id__isnull=True)
        report_data = []
        for po in queryset.order_by("created_at"):
            report_data.append(
                {
                    "created_at": po.created_at.strftime("%Y/%m/%d")
                    if po.created_at
                    else "",
                    "order_number": po.order_number or "",
                    "material_code": po.product.code if po.product else "",
                    "material_name": po.product.name if po.product else "",
                    "target_qty": float(po.target_qty) if po.target_qty else 0.0,
                    "actual_qty": float(po.actual_qty)
                    if po.actual_qty is not None
                    else 0.0,
                    "completed_date": po.completed_date.strftime("%Y/%m/%d")
                    if po.completed_date
                    else "",
                }
            )

        return Response(report_data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="replace_batch")
    @transaction.atomic
    def replace_batch(self, request, pk=None):
        """
        替換生產單與 MRP 中的原物料批號 (支援一換多)
        """
        user = self.get_valid_user()
        po = self.get_object()

        material_code = request.data.get("material_code")
        old_batch_number = request.data.get("old_batch_number")
        old_used_qty_raw = request.data.get("old_used_qty", 0)
        replacements = request.data.get(
            "replacements", []
        )  # [{ "batch_number": "...", "used_qty": ... }]

        # 兼容舊版單筆 payload 格式
        if not replacements and request.data.get("new_batch_number"):
            replacements = [
                {
                    "batch_number": request.data.get("new_batch_number"),
                    "used_qty": request.data.get("new_used_qty", 0),
                }
            ]

        try:
            old_used_qty = Decimal(str(old_used_qty_raw))
        except (InvalidOperation, ValueError, TypeError):
            return Response(
                {"error": "舊數量格式錯誤"}, status=status.HTTP_400_BAD_REQUEST
            )

        if not material_code or not old_batch_number or not replacements:
            return Response(
                {"error": "缺少必要參數"}, status=status.HTTP_400_BAD_REQUEST
            )

        if old_used_qty < 0:
            return Response(
                {"error": "舊使用量不能為負數"}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            # 1. 鎖定舊批號庫存並歸還數量
            try:
                old_batch = BatchInventory.objects.select_for_update().get(
                    batch_number=old_batch_number,
                    material__code=material_code,
                    is_active=True,
                )
            except BatchInventory.DoesNotExist:
                return Response(
                    {"error": f"找不到舊批號庫存: {old_batch_number}"},
                    status=status.HTTP_404_NOT_FOUND,
                )

            old_batch.remaining_qty += old_used_qty
            old_batch.save(update_fields=["remaining_qty"])

            processed_replacements = []

            # 2. 驗證並扣除所有新替換批號的庫存
            for rep in replacements:
                new_b_num = rep.get("batch_number")
                try:
                    new_q = Decimal(str(rep.get("used_qty", 0)))
                except (InvalidOperation, ValueError, TypeError):
                    return Response(
                        {"error": f"批號 {new_b_num} 數量格式錯誤"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if new_q <= 0:
                    return Response(
                        {"error": f"新批號 {new_b_num} 的使用量必須大於零"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                try:
                    new_batch = BatchInventory.objects.select_for_update().get(
                        batch_number=new_b_num,
                        material__code=material_code,
                        is_active=True,
                    )
                except BatchInventory.DoesNotExist:
                    return Response(
                        {"error": f"找不到新批號庫存: {new_b_num}"},
                        status=status.HTTP_404_NOT_FOUND,
                    )

                if new_batch.remaining_qty < new_q:
                    return Response(
                        {
                            "error": f"新批號 {new_b_num} 庫存不足 (當前剩餘: {new_batch.remaining_qty})"
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                new_batch.remaining_qty -= new_q
                new_batch.save(update_fields=["remaining_qty"])

                processed_replacements.append(
                    {"batch_obj": new_batch, "used_qty": new_q}
                )

            # 3. 更新 ProductionOrder 與 MRP 的 materials_info JSON
            def update_json_materials(materials_list):
                for mat in materials_list:
                    if mat.get("code") == material_code:
                        batches = mat.get("batches", [])
                        updated_batches = []

                        for b in batches:
                            current_b_num = b.get("batch_number")
                            if current_b_num == old_batch_number:
                                continue  # 移除舊批號節點

                            matched_rep = next(
                                (
                                    r
                                    for r in processed_replacements
                                    if r["batch_obj"].batch_number == current_b_num
                                ),
                                None,
                            )
                            if matched_rep:
                                curr_used = Decimal(
                                    str(b.get("used", "0")).strip() or "0"
                                )
                                b["used"] = str(curr_used + matched_rep["used_qty"])
                                b["available"] = float(
                                    matched_rep["batch_obj"].remaining_qty
                                )
                                b["received_date"] = (
                                    matched_rep["batch_obj"].received_date.strftime(
                                        "%Y-%m-%d"
                                    )
                                    if matched_rep["batch_obj"].received_date
                                    else None
                                )
                                matched_rep["handled"] = True
                            updated_batches.append(b)

                        for rep in processed_replacements:
                            if not rep.get("handled"):
                                updated_batches.append(
                                    {
                                        "id": rep["batch_obj"].id,
                                        "batch_number": rep["batch_obj"].batch_number,
                                        "used": str(rep["used_qty"]),
                                        "available": float(
                                            rep["batch_obj"].remaining_qty
                                        ),
                                        "received_date": (
                                            rep["batch_obj"].received_date.strftime(
                                                "%Y-%m-%d"
                                            )
                                            if rep["batch_obj"].received_date
                                            else None
                                        ),
                                    }
                                )

                        mat["batches"] = updated_batches

            po_materials = po.materials_info or []
            update_json_materials(po_materials)
            po.materials_info = po_materials
            po.save(update_fields=["materials_info"])

            try:
                mrp = MaterialRequirementPlan.objects.get(
                    mrp_id=po.order_number, is_active=True
                )
                mrp_info = mrp.batch_inventory_info or []
                update_json_materials(mrp_info)
                mrp.batch_inventory_info = mrp_info
                mrp.save(update_fields=["batch_inventory_info"])
            except MaterialRequirementPlan.DoesNotExist:
                pass

            rep_summary = ", ".join(
                [
                    f"{r['batch_obj'].batch_number} (用量 {r['used_qty']})"
                    for r in processed_replacements
                ]
            )
            self._record_db_log(
                po,
                user,
                f"{user.last_name}{user.first_name} 替換了生產單 {po.order_number} 內物料 [{material_code}] 的批號，將 {old_batch_number} (用量 {old_used_qty}) 替換為: {rep_summary}",
            )

            return Response(
                {"message": "批號替換與庫存更新成功"}, status=status.HTTP_200_OK
            )

        except Exception as e:
            return Response(
                {"error": f"系統發生未預期錯誤，已自動還原庫存 ({e!s})"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def list(self, request, *args, **kwargs):
        """
        取得生產單列表 (支援多種條件篩選)
        """
        queryset = self.get_queryset()

        search_keyword = request.query_params.get("search")
        if search_keyword:
            queryset = queryset.filter(
                models.Q(order_number__icontains=search_keyword)
                | models.Q(product__name__icontains=search_keyword)
                | models.Q(product__code__icontains=search_keyword)
            )

        is_in_house = request.query_params.get("is_in_house")
        if is_in_house == "true":
            queryset = queryset.filter(is_in_house=True)
        elif is_in_house == "false":
            queryset = queryset.filter(is_in_house=False)

        product_keyword = request.query_params.get("product")
        if product_keyword:
            queryset = queryset.filter(
                models.Q(product__name__icontains=product_keyword)
                | models.Q(product__code__icontains=product_keyword)
            )

        vendor_keyword = request.query_params.get("vendor")
        if vendor_keyword:
            queryset = queryset.filter(vendor_info__name__icontains=vendor_keyword)

        parent_id = request.query_params.get("parent_id")
        if parent_id:
            queryset = queryset.filter(parent_id=parent_id)

        is_root = request.query_params.get("is_root")
        if is_root == "true":
            queryset = queryset.filter(models.Q(parent_id__isnull=True))

        start_date_str = request.query_params.get("start_date")
        end_date_str = request.query_params.get("end_date")

        if start_date_str:
            try:
                start_date = datetime.strptime(start_date_str, "%Y-%m-%d").replace(
                    hour=0,
                    minute=0,
                    second=0,
                    microsecond=0,
                    tzinfo=UTC,
                )

                queryset = queryset.filter(created_at__gte=start_date)
            except ValueError:
                pass

        if end_date_str:
            try:
                end_date = datetime.strptime(end_date_str, "%Y-%m-%d").replace(
                    hour=23,
                    minute=59,
                    second=59,
                    microsecond=999999,
                    tzinfo=UTC,
                )

                queryset = queryset.filter(created_at__lte=end_date)
            except ValueError:
                pass
        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    def retrieve(self, request, *args, **kwargs):
        """
        取得單一生產單詳細資訊
        """
        instance = self.get_object()
        serializer = self.get_serializer(instance)

        data = serializer.data

        if not instance.parent_id:
            prefix = f"{instance.order_number}-"
            children = (
                self.get_queryset()
                .filter(order_number__startswith=prefix)
                .order_by("created_at")
            )

            data["children_orders"] = ProductionOrderSerializer(
                children, many=True
            ).data

        return Response(data)

    @action(detail=False, methods=["post"], url_path="create_in_house")
    @transaction.atomic
    def create_in_house(self, request):
        """廠內自製建單（參考 convert_to_production，不走 MRP、不建母單成品 BatchInventory）"""
        user = self.get_valid_user()
        product_id = request.data.get("product_id")
        target_qty_raw = request.data.get("target_qty")
        order_number = str(request.data.get("batch_number") or "").strip()
        materials_info = request.data.get("materials_info") or []
        note = str(request.data.get("note") or "廠內預存成品庫存").strip()
        spec = str(request.data.get("spec") or "").strip()
        sales_unit = str(request.data.get("sales_unit") or "").strip()

        if not product_id or not order_number:
            raise ValidationError("請提供成品 product_id 與生產單號 batch_number。")

        try:
            target_qty = Decimal(str(target_qty_raw))
        except (InvalidOperation, ValueError, TypeError):
            raise ValidationError("預計製作數量格式錯誤。")
        if target_qty <= 0:
            raise ValidationError("製作數量必須大於 0。")

        product = Material.objects.filter(
            id=product_id, type="PRODUCT", is_active=True
        ).first()
        if not product:
            raise ValidationError("找不到啟用中的成品物料。")

        if ProductionOrder.objects.filter(order_number=order_number).exists():
            raise ValidationError(f"生產單號「{order_number}」已存在。")

        if not isinstance(materials_info, list):
            raise ValidationError("materials_info 必須是陣列格式。")

        # 1. 參考 convert_to_production：先驗證批號與庫存（略過 SEMI）
        deduction_plan = []
        for material_item in materials_info:
            if not isinstance(material_item, dict):
                continue
            mat_type = str(material_item.get("type") or "").upper()
            mat_name = material_item.get("materialName") or "未知物料"
            if mat_type == "SEMI":
                continue

            try:
                required_qty = Decimal(str(material_item.get("requiredQty") or "0"))
            except (InvalidOperation, ValueError, TypeError):
                raise ValidationError(f"物料 {mat_name} 需求數量格式錯誤。")

            batches_list = material_item.get("batches") or []
            total_used_for_mat = Decimal(0)
            selected_batch_count = 0

            for batch in batches_list:
                used_raw = batch.get("used", "")
                if used_raw in [None, ""]:
                    continue
                try:
                    used_qty = Decimal(str(used_raw))
                except (InvalidOperation, ValueError, TypeError):
                    raise ValidationError(
                        f"批次 {batch.get('batch_number') or '未知批號'} 使用量格式錯誤。"
                    )
                if used_qty < 0:
                    raise ValidationError(
                        f"批次 {batch.get('batch_number') or '未知批號'} 使用量不得為負數。"
                    )
                if used_qty == 0:
                    continue

                batch_id = batch.get("id")
                if not batch_id:
                    raise ValidationError(
                        f"物料 {mat_name} 尚未選擇有效的批號庫存，無法建立生產單。"
                    )
                try:
                    inventory = BatchInventory.objects.select_for_update().get(
                        id=batch_id, is_active=True
                    )
                except BatchInventory.DoesNotExist:
                    raise ValidationError(
                        f"找不到啟用中的批次庫存 ID: {batch_id}（物料: {mat_name}）。"
                    )
                if inventory.remaining_qty < used_qty:
                    raise ValidationError(
                        f"庫存不足！物料 {mat_name} 批次 {inventory.batch_number} 剩餘 {inventory.remaining_qty}，需扣除 {used_qty}。"
                    )

                selected_batch_count += 1
                total_used_for_mat += used_qty
                deduction_plan.append((inventory, used_qty))

            if required_qty > 0 and (
                selected_batch_count == 0
                or total_used_for_mat + Decimal("0.0001") < required_qty
            ):
                raise ValidationError(
                    f"物料 {mat_name} 批號未選齊或庫存不足（需求 {required_qty}，已分配 {total_used_for_mat}）。"
                )

        # 2. 驗證通過後才實際扣庫
        for inventory, used_qty in deduction_plan:
            inventory.remaining_qty -= used_qty
            inventory.save(update_fields=["remaining_qty"])

        def _generate_qc_metrics(mat):
            standards = getattr(mat, "qc_standards", []) or []
            return [
                {
                    **dict(std),
                    "actual_value_num": None,
                    "actual_value_text": None,
                    "is_passed": None,
                    "remark": "",
                }
                for std in standards
            ]

        def _smart_sort_key(item):
            seq_str = str(item.get("sequence_num") or "").strip()
            req_qty = float(item.get("requiredQty") or 0)
            return (0, seq_str, -req_qty) if seq_str else (1, "", -req_qty)

        sorted_materials = sorted(
            [m for m in materials_info if isinstance(m, dict)],
            key=_smart_sort_key,
        )

        vendor_info = {
            "code": "IN_HOUSE",
            "name": "廠內自製預存",
            "logistics": "廠內備庫",
            "notes": note,
            "spec": spec or getattr(product, "spec", "") or "",
            "sales_unit": sales_unit or getattr(product, "unit", "KG"),
        }

        po = ProductionOrder.objects.create(
            order_number=order_number,
            product=product,
            target_qty=target_qty,
            materials_info=sorted_materials,
            vendor_info=vendor_info,
            qc_metrics=_generate_qc_metrics(product),
            is_in_house=True,
            created_by=user,
        )

        full_username = self._format_user_name(user)
        self._record_db_log(
            po,
            user,
            f"{full_username} 建立了廠內生產單 #{order_number}（數量 {target_qty}）並扣除批號庫存",
        )

        return Response(
            ProductionOrderSerializer(po).data,
            status=status.HTTP_201_CREATED,
        )

    def _extract_batch_usage_map(self, materials_info):
        """將 materials_info 彙整成 {(batch_id, batch_number, mat_code): Decimal(used)}"""
        usage_map = {}
        if not isinstance(materials_info, list):
            return usage_map

        for mat in materials_info:
            if not isinstance(mat, dict) or mat.get("type") in {
                "CHILD_PRODUCT",
                "PACKAGING",
            }:
                continue
            mat_code = str(mat.get("code") or "").strip()
            for b in mat.get("batches") or []:
                if not isinstance(b, dict):
                    continue
                used_raw = b.get("used", "")
                if used_raw in [None, ""]:
                    continue
                try:
                    used_qty = Decimal(str(used_raw))
                except (InvalidOperation, ValueError, TypeError):
                    continue
                if used_qty <= 0:
                    continue

                b_id = b.get("id")
                b_num = str(b.get("batch_number") or "").strip()
                if not b_id and not b_num:
                    continue

                key = (b_id, b_num, mat_code)
                usage_map[key] = usage_map.get(key, Decimal("0.0000")) + used_qty
        return usage_map

    def _extract_effective_usage_map(self, materials_info):
        """回傳 {(batch_id, batch_number, mat_code): Decimal(effective_used)}；有 actual_used 以 actual_used 為準"""
        usage_map = {}
        if not isinstance(materials_info, list):
            return usage_map

        for mat in materials_info:
            if not isinstance(mat, dict) or mat.get("type") in {
                "CHILD_PRODUCT",
                "PACKAGING",
            }:
                continue
            mat_code = str(mat.get("code") or "").strip()
            for b in mat.get("batches") or []:
                if not isinstance(b, dict):
                    continue
                used_raw = b.get("used", "")
                actual_raw = b.get("actual_used", "")
                loss_raw = b.get("loss_qty", "")

                try:
                    req_used = (
                        Decimal(str(used_raw))
                        if used_raw not in [None, ""]
                        else Decimal(0)
                    )
                except (InvalidOperation, ValueError, TypeError):
                    req_used = Decimal(0)

                try:
                    loss_val = (
                        Decimal(str(loss_raw))
                        if loss_raw not in [None, ""]
                        else Decimal(0)
                    )
                except (InvalidOperation, ValueError, TypeError):
                    loss_val = Decimal(0)

                has_actual = actual_raw not in [None, ""]
                if has_actual:
                    try:
                        actual_used = Decimal(str(actual_raw))
                    except (InvalidOperation, ValueError, TypeError):
                        continue
                    if loss_val > 0 and abs(
                        actual_used - (req_used + loss_val)
                    ) > Decimal("0.0001"):
                        raise ValidationError(
                            f"物料 {mat.get('materialName') or mat_code} 批號 {b.get('batch_number') or ''} 實際用量 ({actual_used}) 須等於配方用量加耗損量 ({req_used + loss_val})。"
                        )
                    eff_used = actual_used
                else:
                    if loss_val > 0:
                        raise ValidationError(
                            f"物料 {mat.get('materialName') or mat_code} 批號 {b.get('batch_number') or ''} 已輸入耗損量，必須同時輸入實際用量。"
                        )
                    eff_used = req_used

                if eff_used <= 0:
                    continue

                b_id = b.get("id")
                b_num = str(b.get("batch_number") or "").strip()
                if not b_id and not b_num:
                    continue

                key = (b_id, b_num, mat_code)
                usage_map[key] = usage_map.get(key, Decimal("0.0000")) + eff_used
        return usage_map

    def _lock_batch_inventory(self, batch_id=None, batch_number=None, mat_code=None):
        qs = BatchInventory.objects.select_for_update()
        if batch_id is not None and str(batch_id).isdigit():
            batch = qs.filter(id=int(batch_id)).first()
            if batch:
                return batch
        if batch_number:
            num = str(batch_number).strip()
            if mat_code:
                batch = qs.filter(batch_number=num, material__code=mat_code).first()
                if batch:
                    return batch
            batch = qs.filter(batch_number=num).first()
            if batch:
                return batch
        return None

    @transaction.atomic
    def perform_update(self, serializer):
        instance = ProductionOrder.objects.select_for_update().get(
            pk=serializer.instance.pk
        )
        old_materials = instance.materials_info or []
        old_target_qty = instance.target_qty or Decimal("0.0000")

        req_completed = serializer.validated_data.get(
            "is_completed", instance.is_completed
        )
        req_completed_date = serializer.validated_data.get(
            "completed_date", instance.completed_date
        )
        req_actual_qty = serializer.validated_data.get(
            "actual_qty", instance.actual_qty
        )

        if req_completed:
            if req_actual_qty is None or Decimal(str(req_actual_qty)) <= 0:
                raise ValidationError(
                    "標記為「製造完成」時，必須填寫大於 0 的最終實際產量。"
                )
            if not req_completed_date:
                serializer.validated_data["completed_date"] = timezone.localdate()

        # 先驗證新資料（耗損 / 實際用量算數與必填）
        incoming_materials = serializer.validated_data.get(
            "materials_info", old_materials
        )
        old_effective = self._extract_effective_usage_map(old_materials)
        new_effective = self._extract_effective_usage_map(incoming_materials)

        super().perform_update(serializer)
        updated = serializer.instance
        new_target_qty = updated.target_qty or Decimal("0.0000")

        # 1A. Rollback：先將舊單據的有效用量加回對應批號
        for key, old_eff in old_effective.items():
            if old_eff <= 0:
                continue
            b_id, b_num, mat_code = key
            batch_inv = self._lock_batch_inventory(
                batch_id=b_id, batch_number=b_num, mat_code=mat_code
            )
            if batch_inv:
                batch_inv.remaining_qty = min(
                    batch_inv.original_qty, batch_inv.remaining_qty + old_eff
                )
                batch_inv.save(update_fields=["remaining_qty"])

        # 1B. Apply：再依新單據的有效用量扣回對應批號（最低到 0）
        for key, new_eff in new_effective.items():
            if new_eff <= 0:
                continue
            b_id, b_num, mat_code = key
            batch_inv = self._lock_batch_inventory(
                batch_id=b_id, batch_number=b_num, mat_code=mat_code
            )
            if not batch_inv:
                raise ValidationError(
                    f"找不到批號庫存（批號：{b_num or b_id}），無法更新用量。"
                )
            batch_inv.remaining_qty = max(
                Decimal("0.0000"), batch_inv.remaining_qty - new_eff
            )
            batch_inv.save(update_fields=["remaining_qty"])

        # 2. 若預計產量變動，同步該單產生的成品／半成品批號庫存
        qty_delta = new_target_qty - old_target_qty
        if qty_delta != 0 and updated.order_number:
            prod_batch = (
                BatchInventory.objects.select_for_update()
                .filter(
                    material=updated.product,
                    batch_number=updated.order_number,
                    is_active=True,
                )
                .first()
            )
            if prod_batch:
                next_remaining = prod_batch.remaining_qty + qty_delta
                if next_remaining < 0:
                    raise ValidationError(
                        f"批號 {prod_batch.batch_number} 已被出貨消耗，無法將產量縮減至 {new_target_qty}。"
                    )
                prod_batch.original_qty = max(
                    prod_batch.original_qty + qty_delta, Decimal("0.0000")
                )
                prod_batch.remaining_qty = next_remaining
                prod_batch.save(update_fields=["original_qty", "remaining_qty"])

    @transaction.atomic
    def perform_destroy(self, instance):
        user = self.get_valid_user()
        full_username = f"{user.last_name}{user.first_name}".strip() or user.username

        root_order = ProductionOrder.objects.select_for_update().get(pk=instance.pk)
        child_orders = list(
            ProductionOrder.objects.select_for_update().filter(
                parent_id=root_order.order_number, is_active=True
            )
        )
        target_orders = [root_order] + child_orders

        # 1. 若已有啟用中的銷貨單，禁止刪除
        for po in target_orders:
            if po.delivery_notes.filter(is_active=True).exists():
                raise ValidationError(
                    f"生產單 {po.order_number} 已有啟用中的銷貨單，請先作廢銷貨單再刪除。"
                )

        # 2. 回沖原料批號庫存
        for po in target_orders:
            usage_map = self._extract_batch_usage_map(po.materials_info)
            for key, used_qty in usage_map.items():
                b_id, b_num, mat_code = key
                batch_inv = self._lock_batch_inventory(
                    batch_id=b_id, batch_number=b_num, mat_code=mat_code
                )
                if batch_inv:
                    batch_inv.remaining_qty = min(
                        batch_inv.original_qty, batch_inv.remaining_qty + used_qty
                    )
                    batch_inv.save(update_fields=["remaining_qty"])

        # 3. 回收該單產生的成品／半成品批號庫存
        for po in target_orders:
            if not po.order_number:
                continue
            produced_batch = (
                BatchInventory.objects.select_for_update()
                .filter(
                    material=po.product,
                    batch_number=po.order_number,
                    is_active=True,
                )
                .first()
            )
            if produced_batch:
                consumed_qty = (
                    produced_batch.original_qty - produced_batch.remaining_qty
                )
                if consumed_qty > 0:
                    raise ValidationError(
                        f"批號 {produced_batch.batch_number} 已有 {consumed_qty} 庫存被下游使用，無法刪除生產單。"
                    )
                produced_batch.remaining_qty = Decimal("0.0000")
                produced_batch.is_active = False
                produced_batch.save(update_fields=["remaining_qty", "is_active"])

        # 4. 軟刪生產單與子單
        for po in target_orders:
            po.is_active = False
            po.save(update_fields=["is_active"])

        # 5. 更新合併群組 relation：停用該單成員；若群組剩餘有效成員 < 2 則停用群組
        affected_group_ids = list(
            ProductionOrderMergeMember.objects.filter(
                production_order_id__in=[o.id for o in target_orders],
                is_active=True,
            ).values_list("group_id", flat=True)
        )
        if affected_group_ids:
            ProductionOrderMergeMember.objects.filter(
                production_order_id__in=[o.id for o in target_orders],
                is_active=True,
            ).update(is_active=False)

            for g_id in set(affected_group_ids):
                remaining_count = ProductionOrderMergeMember.objects.filter(
                    group_id=g_id, is_active=True
                ).count()
                if remaining_count < 2:
                    ProductionOrderMergeGroup.objects.filter(pk=g_id).update(
                        is_active=False
                    )

        self._record_db_log(
            root_order,
            user,
            f"{full_username} 刪除了生產單 #{root_order.order_number}（含 {len(child_orders)} 張子單）並回沖批號庫存",
        )


class MaterialRequirementPlanViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = (
        MaterialRequirementPlan.objects.filter(
            is_active=True,
        )
        .prefetch_related("customer_orders")
        .order_by("-created_at")
    )
    serializer_class = MaterialRequirementPlanSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

        # return [IsAuthenticated(), IsAdminOrEmployerOrReadOnly()]

    @action(detail=False, methods=["get"])
    def daily_sequence(self, request):
        """取得今日 MRP 流水號的下一個可用號碼"""
        today_str = timezone.localtime(timezone.now()).strftime("%Y%m%d")
        prefix = f"P{today_str}"

        mrp_ids = MaterialRequirementPlan.objects.filter(
            mrp_id__startswith=prefix
        ).values_list("mrp_id", flat=True)

        max_seq = 0
        for mrp_id in mrp_ids:
            suffix = mrp_id[len(prefix) :]
            seq_str = suffix.split("-")[0]

            if seq_str.isdigit():
                max_seq = max(max_seq, int(seq_str))

        return Response({"sequence": max_seq + 1, "prefix": prefix})

    @action(detail=False, methods=["post"])
    @transaction.atomic
    def bulk_create_drafts(self, request):
        user = self.get_valid_user()
        vendor_data = request.data.get("vendor_data")
        root_mrp = request.data.get("parent_mrp_payload")

        if not root_mrp:
            return Response(
                {"error": "缺少單據資料"}, status=status.HTTP_400_BAD_REQUEST
            )

        v_info_json = {
            "name": vendor_data.get("name"),
            "logistics": vendor_data.get("logisticsProvider"),
            "shipping_date": vendor_data.get("shippingDate"),
            "address": vendor_data.get("address"),
            "phone": vendor_data.get("phone"),
            "notes": vendor_data.get("notes"),
            "code": vendor_data.get("code"),
            "tax_id": vendor_data.get("tax_id"),
            "changeover_fee": vendor_data.get("changeover_fee", 0),
            "shipping_fee": vendor_data.get("shipping_fee", 0),
            "package_order_note": (vendor_data.get("package_order_note") or "").strip(),
        }

        created_mrps = []

        def save_mrp_recursive(mrp_data, parent_id=None):
            # 🌟 防禦性處理：相容 Frontend 傳來的 Object 或 Array
            batch_info_raw = mrp_data.get("batch_inventory_info", [])
            if isinstance(batch_info_raw, dict):
                batch_info = list(batch_info_raw.values())
            else:
                batch_info = batch_info_raw

            if not batch_info:
                return False

            mrp_id = mrp_data.get("id")
            product_id = mrp_data.get("productId")
            qty = mrp_data.get("qty")

            # 🌟 修正：qty 有可能是 0，所以不能只用 truthy 判斷，需明確檢查 is not None
            if not mrp_id or not product_id or qty is None:
                return False

            new_mrp = MaterialRequirementPlan.objects.create(
                mrp_id=mrp_id,
                parent_id=parent_id,
                vendor_info=v_info_json,
                batch_inventory_info=batch_info,
                product_id=product_id,
                required_qty=qty,
                created_by=user,
            )

            created_mrps.append(
                {
                    "id": new_mrp.id,
                    "parent_id": parent_id,
                    "product_id": product_id,
                }
            )
            self._record_db_log(
                new_mrp, user, f"{user.last_name}{user.first_name} 建立此需求單草稿"
            )

            children = mrp_data.get("children_mrp", [])
            for child in children:
                save_mrp_recursive(child, parent_id=mrp_id)

            return True

        for r in root_mrp:
            save_mrp_recursive(r)

        return Response(created_mrps, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=["post"])
    @transaction.atomic
    def convert_to_production(self, request):
        """將 MRP 草稿轉為生產單"""
        user = self.get_valid_user()
        mrp_id = request.data.get("mrp_id")

        outer_pack_id = request.data.get("outer_pack_id")
        inner_pack_id = request.data.get("inner_pack_id")
        spec = request.data.get("spec", "")
        sales_unit = request.data.get("sales_unit", "")
        sales_pack_unit = request.data.get("sales_pack_unit", "")
        quotation_id = request.data.get("quotation_id")
        is_in_house = bool(request.data.get("is_in_house", False))

        if not mrp_id:
            raise ValidationError("無效的 MRP 單據 ID")

        try:
            parent_mrp = self.get_queryset().get(
                id=mrp_id, status=MaterialRequirementPlan.STATUS_CHOICES[0][0]
            )
        except MaterialRequirementPlan.DoesNotExist:
            raise ValidationError("找不到此 MRP 母單")

        children_mrps = []
        current_parent_ids = [parent_mrp.mrp_id]

        while current_parent_ids:
            layer_children = list(
                MaterialRequirementPlan.objects.filter(
                    parent_id__in=current_parent_ids,
                    status=MaterialRequirementPlan.STATUS_CHOICES[0][0],
                )
            )
            if not layer_children:
                break

            children_mrps.extend(layer_children)
            current_parent_ids = [c.mrp_id for c in layer_children]

        all_mrps = [parent_mrp] + children_mrps

        # 1. 嚴格驗證批號選擇與 remaining_qty 是否足夠（若缺料或未選批號，直接擋下且不建立 ProductionOrder）
        deduction_plan = []
        for mrp in all_mrps:
            batch_info_list = (
                mrp.batch_inventory_info
                if isinstance(mrp.batch_inventory_info, list)
                else []
            )
            for material_item in batch_info_list:
                mat_type = str(material_item.get("type") or "").upper()
                mat_name = material_item.get("materialName") or "未知物料"
                if mat_type == "SEMI":
                    continue

                try:
                    required_qty = Decimal(str(material_item.get("requiredQty") or "0"))
                except (InvalidOperation, ValueError, TypeError):
                    raise ValidationError(
                        f"MRP {mrp.mrp_id} 物料 {mat_name} 需求數量格式錯誤"
                    )

                batches_list = material_item.get("batches") or []
                total_used_for_mat = Decimal(0)
                selected_batch_count = 0

                for batch in batches_list:
                    used_raw = batch.get("used", "")
                    if used_raw in [None, ""]:
                        continue
                    try:
                        used_qty = Decimal(str(used_raw))
                    except (InvalidOperation, ValueError, TypeError):
                        raise ValidationError(
                            f"批次 {batch.get('batch_number') or '未知批號'} 使用量格式錯誤"
                        )

                    if used_qty < 0:
                        raise ValidationError(
                            f"批次 {batch.get('batch_number') or '未知批號'} 使用量不得為負數"
                        )
                    if used_qty == 0:
                        continue

                    batch_id = batch.get("id")
                    if not batch_id:
                        raise ValidationError(
                            f"物料 {mat_name} 尚未選擇有效的批號庫存，無法建立生產單"
                        )

                    try:
                        inventory = BatchInventory.objects.select_for_update().get(
                            id=batch_id, is_active=True
                        )
                    except BatchInventory.DoesNotExist:
                        raise ValidationError(
                            f"找不到啟用中的批次庫存 ID: {batch_id}（物料: {mat_name}），無法建立生產單"
                        )

                    if inventory.remaining_qty < used_qty:
                        raise ValidationError(
                            f"庫存不足！物料 {mat_name} 批次 {inventory.batch_number} 剩餘 {inventory.remaining_qty}，但需要扣除 {used_qty}，無法建立生產單"
                        )

                    selected_batch_count += 1
                    total_used_for_mat += used_qty
                    deduction_plan.append((inventory, used_qty))

                if required_qty > 0 and (
                    selected_batch_count == 0
                    or total_used_for_mat + Decimal("0.0001") < required_qty
                ):
                    raise ValidationError(
                        f"物料 {mat_name} 批號未選齊或庫存不足（需求 {required_qty}，已分配 {total_used_for_mat}），無法建立生產單"
                    )

        # 2. 通過驗證後才實際扣除庫存
        for inventory, used_qty in deduction_plan:
            inventory.remaining_qty -= used_qty
            inventory.save(update_fields=["remaining_qty"])

        def _generate_qc_metrics(product):
            standards = getattr(product, "qc_standards", [])
            if not standards:
                return []
            metrics = []
            for std in standards:
                metric = dict(std)
                metric.update(
                    {
                        "actual_value_num": None,
                        "actual_value_text": None,
                        "is_passed": None,
                        "remark": "",
                    }
                )
                metrics.append(metric)
            return metrics

        def _smart_sort_key(item):
            seq = item.get("sequence_num")
            seq_str = str(seq).strip() if seq is not None else ""
            req_qty = float(item.get("requiredQty", 0))

            if seq_str:
                return (0, seq_str, -req_qty)
            else:
                return (1, "", -req_qty)

        created_pos = []
        mrp_to_po_map = {}

        children_by_parent = {}
        for child in children_mrps:
            if child.parent_id not in children_by_parent:
                children_by_parent[child.parent_id] = []
            children_by_parent[child.parent_id].append(child)

        other_materials = sorted(parent_mrp.batch_inventory_info, key=_smart_sort_key)

        parent_vendor_info = (
            parent_mrp.vendor_info.copy() if parent_mrp.vendor_info else {}
        )
        if outer_pack_id is not None:
            parent_vendor_info["outer_pack_id"] = outer_pack_id
        if inner_pack_id is not None:
            parent_vendor_info["inner_pack_id"] = inner_pack_id
        if spec:
            parent_vendor_info["spec"] = spec
        if sales_unit:
            parent_vendor_info["sales_unit"] = sales_unit
        if sales_pack_unit:
            parent_vendor_info["sales_pack_unit"] = sales_pack_unit
        if quotation_id is not None:
            parent_vendor_info["quotation_id"] = quotation_id

        parent_po = ProductionOrder.objects.create(
            order_number=parent_mrp.mrp_id,
            product=parent_mrp.product,
            target_qty=parent_mrp.required_qty,
            materials_info=other_materials,
            vendor_info=parent_vendor_info,
            qc_metrics=_generate_qc_metrics(parent_mrp.product),
            is_in_house=is_in_house,
            created_by=user,
        )
        created_pos.append(parent_po)
        mrp_to_po_map[parent_mrp.mrp_id] = parent_po

        BatchInventory.objects.get_or_create(
            material=parent_po.product,
            batch_number=parent_po.order_number,
            defaults={
                "original_qty": parent_po.target_qty,
                "remaining_qty": parent_po.target_qty,
                "received_date": timezone.now().date(),
                "created_by": user,
            },
        )

        def create_child_pos(current_mrp_id, current_po):
            if current_mrp_id not in children_by_parent:
                return

            layer_children = sorted(
                children_by_parent[current_mrp_id], key=lambda x: x.created_at
            )

            child_po_infos = []

            for child_mrp in layer_children:
                new_order_number = child_mrp.mrp_id
                child_product_code = getattr(child_mrp.product, "code", "")

                semi_seq = ""
                for m in current_po.materials_info:
                    if m.get("code") == child_product_code and m.get("type") == "SEMI":
                        semi_seq = m.get("sequence_num", "")
                        break

                is_packaging = False
                if isinstance(child_mrp.batch_inventory_info, list):
                    for info in child_mrp.batch_inventory_info:
                        if info.get("is_pack") in [1, "1", True]:
                            is_packaging = True
                            break

                sorted_materials = sorted(
                    child_mrp.batch_inventory_info, key=_smart_sort_key
                )

                child_po = ProductionOrder.objects.create(
                    order_number=new_order_number,
                    parent_id=current_po.order_number,
                    product=child_mrp.product,
                    target_qty=child_mrp.required_qty,
                    materials_info=sorted_materials,
                    vendor_info=child_mrp.vendor_info,
                    qc_metrics=_generate_qc_metrics(child_mrp.product),
                    is_in_house=is_in_house,
                    created_by=user,
                )
                mrp_to_po_map[child_mrp.mrp_id] = child_po
                created_pos.append(child_po)

                if child_po.product.type == "SEMI":
                    BatchInventory.objects.get_or_create(
                        material=child_po.product,
                        batch_number=child_po.order_number,
                        defaults={
                            "original_qty": child_po.target_qty,
                            "remaining_qty": child_po.target_qty,
                            "received_date": timezone.now().date(),
                            "created_by": user,
                        },
                    )

                display_type = "PACKAGING" if is_packaging else "CHILD_PRODUCT"
                display_name = (
                    f"{child_mrp.product.name} (包裝作業)"
                    if is_packaging
                    else child_mrp.product.name
                )

                child_po_infos.append(
                    {
                        "type": display_type,
                        "code": child_product_code,
                        "unit": getattr(child_mrp.product, "unit", ""),
                        "materialName": display_name,
                        "requiredQty": float(child_mrp.required_qty),
                        "isShortage": False,
                        "child_order_number": new_order_number,
                        "batches": [],
                        "sequence_num": semi_seq,
                    }
                )

                create_child_pos(child_mrp.mrp_id, child_po)

            current_po.materials_info = sorted(
                current_po.materials_info + child_po_infos, key=_smart_sort_key
            )
            current_po.save(update_fields=["materials_info"])

        create_child_pos(parent_mrp.mrp_id, parent_po)

        for mrp in all_mrps:
            mrp.status = MaterialRequirementPlan.STATUS_CHOICES[1][0]
            mrp.save(update_fields=["status"])

        return Response(
            {
                "message": "成功轉為生產單並完成扣庫",
                "created_production_orders": [po.order_number for po in created_pos],
            },
            status=status.HTTP_200_OK,
        )


class CharInFilter(filters.BaseInFilter, filters.CharFilter):
    pass


class MaterialFilter(filters.FilterSet):
    type__in = CharInFilter(field_name="type", lookup_expr="in")
    type = filters.CharFilter(field_name="type", lookup_expr="exact")

    class Meta:
        model = Material
        fields = ["code", "type", "phase", "is_active", "is_in_house"]


class MaterialViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    serializer_class = MaterialSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]

    filterset_class = MaterialFilter
    search_fields = ["name", "code", "english_name"]

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_serializer_class(self):
        if self.request.query_params.get("lite") == "true":
            return BOMMaterialDropdownSerializer
        return MaterialSerializer

    @action(detail=False, methods=["get"], url_path="tfda_lookup")
    def tfda_lookup(self, request):
        search_term = request.query_params.get("q", "").strip()
        if not search_term:
            return Response(
                {"message": "error", "error": "請提供搜尋關鍵字 (參數: q)"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            results = TFDALoopUpService.import_tfda_open_data(search_term)
            return Response(results, status=status.HTTP_200_OK)

        except Exception as e:
            return Response(
                {"message": "error", "data": str(e)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @action(detail=True, methods=["get"])
    def historical_prices(self, request, pk=None):
        material = self.get_object()

        # ==========================================
        # 情況一：RAW 與 PACK (回傳明細，供前端畫圖與切換供應商)
        # ==========================================
        if material.type in ["RAW", "PACK"]:
            items = (
                PurchaseRequisitionItem.objects.filter(
                    material=material,
                    is_active=True,
                    requisition__is_active=True,
                    requisition__status="stocked",
                )
                .select_related("requisition", "material_provider")
                .order_by("requisition__request_date")
            )

            data = [
                {
                    "date": item.requisition.request_date.strftime("%Y-%m-%d"),
                    "unit_price": float(item.purchased_price),  # 模型定義的「採購單價」
                    "quantity": float(item.quantity),  # 購買數量
                    "total_price": float(
                        item.purchased_price * item.quantity
                    ),  # 總金額由後端算好
                    "provider": item.material_provider.name
                    if item.material_provider
                    else "未知供應商",
                }
                for item in items
            ]
            return Response({"type": material.type, "data": data})

        # ==========================================
        # 情況二：SEMI 與 PRODUCT (後端處理 BOM 展開與月份斷層 LOCF)
        # ==========================================
        elif material.type in ["SEMI", "PRODUCT"]:
            boms = material.main_product.filter(is_active=True)
            if not boms.exists():
                return Response({"type": material.type, "data": []})

            base_qty = float(boms.first().base_quantity)
            components_history = {}
            all_months = set()

            # 1. 收集每個子物料的「歷史月平均單價」
            for bom in boms:
                child = bom.child
                req_ratio = float(bom.quantity_required) / base_qty

                monthly_avg = (
                    PurchaseRequisitionItem.objects.filter(
                        material=child,
                        is_active=True,
                        requisition__is_active=True,
                        requisition__status="stocked",
                    )
                    .annotate(month=TruncMonth("requisition__request_date"))
                    .values("month")
                    .annotate(avg_price=Avg("purchased_price"))
                    .order_by("month")
                )

                history_map = {
                    m["month"].strftime("%Y-%m"): float(m["avg_price"])
                    for m in monthly_avg
                    if m["month"]
                }
                components_history[child.id] = {
                    "name": child.name,  # 🌟 紀錄子物料名稱供前端顯示
                    "ratio": req_ratio,
                    "history": history_map,
                    "fallback_price": float(child.estimated_cost),
                }
                all_months.update(history_map.keys())

            # 2. 處理「月份斷層」並加總當月 BOM 總成本與成本結構
            sorted_months = sorted(all_months)
            data = []

            last_known_price = {
                child_id: info["fallback_price"]
                for child_id, info in components_history.items()
            }

            for month_str in sorted_months:
                total_monthly_cost = 0
                breakdown = []  # 🌟 準備存放該月的成本細項

                for child_id, info in components_history.items():
                    if month_str in info["history"]:
                        last_known_price[child_id] = info["history"][month_str]

                    # 該物料當月貢獻的成本
                    cost_contribution = last_known_price[child_id] * info["ratio"]
                    total_monthly_cost += cost_contribution

                    # 🌟 寫入 breakdown
                    breakdown.append(
                        {"name": info["name"], "cost": round(cost_contribution, 2)}
                    )

                # 依成本佔比由高到低排序，讓前端顯示更直觀
                breakdown = sorted(breakdown, key=lambda x: x["cost"], reverse=True)

                data.append(
                    {
                        "month": month_str,
                        "unit_price": round(total_monthly_cost, 2),
                        "breakdown": breakdown,  # 🌟 傳給前端
                    }
                )

            return Response({"type": material.type, "data": data})

    def _get_historical_base_cost(self, material):
        """輔助函數：計算不受最新報價影響的歷史純採購成本"""

        three_months_ago = timezone.now().date() - timedelta(days=90)
        recent_purchases = PurchaseRequisitionItem.objects.filter(
            material=material,
            is_active=True,
            requisition__is_active=True,
            requisition__status="stocked",
            requisition__request_date__gte=three_months_ago,
        )
        aggregates = recent_purchases.aggregate(
            total_qty=Sum("quantity"),
            total_val=Sum(
                ExpressionWrapper(
                    F("quantity") * F("purchased_price"), output_field=DecimalField()
                )
            ),
        )
        if aggregates.get("total_qty") and aggregates.get("total_val"):
            return float(round(aggregates["total_val"] / aggregates["total_qty"], 4))

        latest = (
            PurchaseRequisitionItem.objects.filter(
                material=material,
                is_active=True,
                requisition__is_active=True,
                requisition__status="stocked",
            )
            .order_by("-requisition__request_date", "-id")
            .first()
        )
        return float(latest.purchased_price) if latest else 0.0

    def _with_product_semi_prefetch(self, queryset):
        return queryset.prefetch_related(
            Prefetch(
                "package_relations",
                queryset=ProductPackageOrderRelation.objects.filter(
                    is_active=True
                ).select_related("semi_material"),
            )
        )

    def _sync_ingredients_from_raw_materials(self, material, raw_material_ids, user):
        if raw_material_ids is None:
            return

        target_ingredients = []
        for raw_id in raw_material_ids:
            raw_mat = Material.objects.filter(
                id=raw_id, type="RAW", is_active=True
            ).first()
            if not raw_mat:
                continue

            ing = Ingredient.objects.filter(
                source_material=raw_mat, is_active=True
            ).first()
            if not ing:
                ing = Ingredient.objects.create(
                    name=raw_mat.name,
                    source_type="MANUAL",
                    nutrition_fact=raw_mat.nutrition_fact or {},
                    allergen_info=raw_mat.allergen_info or "",
                    is_additive=getattr(raw_mat, "is_additive", False),
                    legal_limit_percent=getattr(raw_mat, "legal_limit_percent", None),
                    additive_license_no=getattr(raw_mat, "additive_license_no", "")
                    or "",
                    license_valid_date=getattr(raw_mat, "license_valid_date", None),
                    source_material=raw_mat,
                    created_by=user,
                )
            target_ingredients.append(ing)

        target_ing_ids = {ing.id for ing in target_ingredients}

        for assoc in material.material_ingredients.filter(is_active=True):
            if assoc.ingredient_id not in target_ing_ids:
                assoc.is_active = False
                assoc.save(update_fields=["is_active"])

        for ing in target_ingredients:
            assoc, created = MaterialIngredient.objects.get_or_create(
                material=material,
                ingredient=ing,
                defaults={"is_active": True},
            )
            if not created and not assoc.is_active:
                assoc.is_active = True
                assoc.save(update_fields=["is_active"])

        material.recalculate_from_ingredients()

    def _apply_raw_material_source(self, serializer):
        source_mat = serializer.validated_data.get("source_material")
        if source_mat and source_mat.type == "RAW":
            if not serializer.validated_data.get("name"):
                serializer.validated_data["name"] = source_mat.name
            if (
                not serializer.validated_data.get("nutrition_fact")
                and source_mat.nutrition_fact
            ):
                serializer.validated_data["nutrition_fact"] = source_mat.nutrition_fact
            if (
                not serializer.validated_data.get("allergen_info")
                and source_mat.allergen_info
            ):
                serializer.validated_data["allergen_info"] = source_mat.allergen_info
            if "is_additive" not in serializer.validated_data and hasattr(
                source_mat, "is_additive"
            ):
                serializer.validated_data["is_additive"] = source_mat.is_additive

    @action(detail=False, methods=["get"], url_path="active_alerts")
    def active_alerts(self, request):
        """主動預警：抓出有漲跌幅的原料，確保同原料的多家供應商都能獨立顯示"""
        today = timezone.now().date()

        active_prices = (
            MaterialProviderPrice.objects.filter(
                is_active=True,
                quotation__is_active=True,
            )
            .filter(
                Q(quotation__valid_until__gte=today)
                | Q(quotation__valid_until__isnull=True)
            )
            .select_related("material", "quotation", "quotation__provider")
            .order_by("-quotation__effective_date", "-id")
        )

        checked_quotes = {}
        for p in active_prices:
            m_id = p.material.id
            prov_id = p.quotation.provider_id if p.quotation else 0
            key = (m_id, prov_id)

            if key not in checked_quotes:
                new_price = float(p.price) if p.price else 0.0
                old_price = (
                    float(p.material.estimated_cost)
                    if p.material.estimated_cost
                    else 0.0
                )
                diff = new_price - old_price

                checked_quotes[key] = {
                    "material": p.material,
                    "new_price": new_price,
                    "old_price": old_price,
                    "diff_percent": round((diff / old_price * 100), 1)
                    if old_price > 0
                    else 0,
                    "provider_name": p.quotation.provider.name
                    if p.quotation.provider
                    else "未知廠商",
                    "effective_date": p.quotation.effective_date,
                }

        def find_parent_ids(curr_mat, ids_set):
            parent_boms = curr_mat.sub_material.filter(is_active=True).values_list(
                "parent_id", flat=True
            )
            for pid in parent_boms:
                if pid not in ids_set:
                    ids_set.add(pid)
                    parent_obj = Material.objects.filter(id=pid).first()
                    if parent_obj:
                        find_parent_ids(parent_obj, ids_set)

        alerts = []
        for key, info in checked_quotes.items():
            material = info["material"]
            affected_product_ids = set()

            find_parent_ids(material, affected_product_ids)

            if affected_product_ids and info["new_price"] != info["old_price"]:
                q_count = (
                    CustomerQuotationItem.objects.filter(
                        product_id__in=affected_product_ids,
                        is_active=True,
                        quotation__is_active=True,
                    )
                    .values("quotation_id")
                    .distinct()
                    .count()
                )

                alerts.append(
                    {
                        "material_id": material.id,
                        "material_code": material.code,
                        "material_name": material.name,
                        "material_type": material.type,
                        "old_price": info["old_price"],
                        "new_price": info["new_price"],
                        "diff_percent": info["diff_percent"],
                        "provider_name": info["provider_name"],
                        "effective_date": info["effective_date"],
                        "affected_products_count": len(affected_product_ids),
                        "affected_quotations_count": q_count,
                    }
                )

        return Response(alerts)

    @action(detail=True, methods=["get"])
    def impact_analysis(self, request, pk=None):
        """詳細追溯分析：並精準抓出該原料在各別 BOM 階層中的實際成本狀況"""
        material = self.get_object()
        today = timezone.now().date()

        global_estimated_cost = (
            float(material.estimated_cost) if material.estimated_cost else 0.0
        )

        active_prices = (
            material.provider_prices.filter(is_active=True, quotation__is_active=True)
            .filter(
                Q(quotation__valid_until__gte=today)
                | Q(quotation__valid_until__isnull=True)
            )
            .select_related("quotation", "quotation__provider")
            .order_by("quotation__provider_id", "-quotation__effective_date", "-id")
        )

        provider_quotes_map = {}
        for pq in active_prices:
            pid = pq.quotation.provider_id
            if pid not in provider_quotes_map:
                new_price = float(pq.price) if pq.price else 0.0
                price_diff = new_price - global_estimated_cost
                diff_percent = (
                    round((price_diff / global_estimated_cost * 100), 2)
                    if global_estimated_cost > 0
                    else 0
                )
                provider_quotes_map[pid] = {
                    "id": pq.id,
                    "provider_id": pid,
                    "provider_name": pq.quotation.provider.name
                    if pq.quotation.provider
                    else "未知廠商",
                    "new_price": new_price,
                    "price_diff": price_diff,
                    "diff_percent": diff_percent,
                    "effective_date": pq.quotation.effective_date.strftime("%Y-%m-%d"),
                }
        provider_quotes = sorted(
            provider_quotes_map.values(), key=lambda x: x["new_price"]
        )

        affected_products_map = {}

        def find_parents(current_material, current_ratio, chain, target_cost_info=None):
            parent_boms = current_material.sub_material.filter(
                is_active=True
            ).select_related("parent", "selected_price", "selected_price__quotation")

            for bom in parent_boms:
                parent_mat = bom.parent
                req = float(bom.quantity_required)
                base = float(bom.base_quantity)
                step_ratio = req / base if base > 0 else 0
                accumulated_ratio = current_ratio * step_ratio

                if target_cost_info is None:
                    cost = 0.0
                    c_type = "NO_DATA"
                    q_id = None
                    is_expired = False

                    if bom.set_cost is not None:
                        cost = float(bom.set_cost)
                        c_type = "SET_COST"
                        q_id = None
                    elif bom.selected_price:
                        q = bom.selected_price.quotation
                        if q and q.valid_until and q.valid_until < today:
                            is_expired = True
                            cost = (
                                float(current_material.estimated_cost)
                                if current_material.estimated_cost
                                else 0.0
                            )
                            c_type = "EXPIRED_PRICE"
                        else:
                            cost = float(bom.selected_price.price)
                            c_type = "SELECTED_PRICE"
                            q_id = bom.selected_price.id
                    elif current_material.estimated_cost:
                        cost = float(current_material.estimated_cost)
                        c_type = "ESTIMATED"
                    else:
                        cost = 0.0
                        c_type = "NO_DATA"

                    step_target_info = {
                        "current_cost": cost,
                        "cost_type": c_type,
                        "bound_quote_id": q_id,
                        "is_expired": is_expired,
                    }
                else:
                    step_target_info = target_cost_info

                # 🌟 將 current_material 的屬性獨立抓出，方便前端取用
                new_chain = chain + [
                    {
                        "code": current_material.code,
                        "name": current_material.name,
                        "req": req,
                        "base": base,
                        "step_ratio": step_ratio,
                    }
                ]

                if parent_mat.id not in affected_products_map:
                    affected_products_map[parent_mat.id] = {
                        "obj": parent_mat,
                        "accumulated_ratio": 0.0,
                        "paths": [],
                    }

                affected_products_map[parent_mat.id]["accumulated_ratio"] += (
                    accumulated_ratio
                )

                is_direct = len(new_chain) == 1
                if is_direct:
                    text = f"直接添加：基準 {base:g} KG 內含 {req:g} KG ({step_ratio * 100:.2f}%)"
                else:
                    text = f"透過「{new_chain[-1]['name']}」帶入：基準 {base:g} KG 內含 {req:g} KG，換算佔比 {accumulated_ratio * 100:.2f}%"

                # 🌟 傳入 step_code, step_name 以及 is_direct 供前端 Stack UI 使用
                affected_products_map[parent_mat.id]["paths"].append(
                    {
                        "text": text,
                        "step_code": new_chain[-1]["code"],
                        "step_name": new_chain[-1]["name"],
                        "is_direct": is_direct,
                        "ratio": accumulated_ratio,
                        "target_cost_info": step_target_info,
                    }
                )

                find_parents(parent_mat, accumulated_ratio, new_chain, step_target_info)

        find_parents(material, 1.0, [])

        product_details = []
        for pid, data in affected_products_map.items():
            parent_mat = data["obj"]

            # 🌟 強制將 is_direct (直投成品原料) 排序在最上面第一列
            sorted_paths = sorted(
                data["paths"], key=lambda x: 0 if x["is_direct"] else 1
            )

            product_details.append(
                {
                    "id": parent_mat.id,
                    "code": parent_mat.code,
                    "name": parent_mat.name,
                    "type": parent_mat.type,
                    "accumulated_ratio": data["accumulated_ratio"],
                    "paths": sorted_paths,
                }
            )

        affected_quotations = []
        if affected_products_map:
            try:
                quotation_items = CustomerQuotationItem.objects.filter(
                    product_id__in=list(affected_products_map.keys()),
                    is_active=True,
                    quotation__is_active=True,
                ).select_related("quotation", "quotation__customer", "product")

                quotation_map = {}
                for item in quotation_items:
                    q_id = item.quotation.id
                    if q_id not in quotation_map:
                        quotation_map[q_id] = {
                            "quotation_id": q_id,
                            "quotation_number": item.quotation.quotation_number,
                            "customer_name": item.quotation.customer.name
                            if item.quotation.customer
                            else "未知客戶",
                            "date": item.quotation.created_at.strftime("%Y-%m-%d"),
                            "affected_items": [],
                        }
                    quotation_map[q_id]["affected_items"].append(
                        {
                            "product_id": item.product.id,
                            "product_code": item.product.code,
                            "product_name": item.product.name,
                            "pricing_multiplier": float(item.pricing_multiplier)
                            if item.pricing_multiplier
                            else 1.000,
                            "accumulated_ratio": affected_products_map[item.product.id][
                                "accumulated_ratio"
                            ],
                        }
                    )
                affected_quotations = list(quotation_map.values())
            except Exception as e:
                print(f"Quotation query error: {e}")

        return Response(
            {
                "material_base_cost": global_estimated_cost,
                "provider_quotes": provider_quotes,
                "affected_products": product_details,
                "affected_quotations": sorted(
                    affected_quotations, key=lambda x: x["date"], reverse=True
                ),
            }
        )

    def get_queryset(self):
        queryset = Material.objects.filter(is_active=True).order_by("-id")
        user = self.request.user

        is_rd = (
            user.is_authenticated
            and hasattr(user, "profile")
            and user.profile.department.upper() == "RD"
        )
        if not is_rd:
            queryset = queryset.filter(phase="IN_PROD")

        is_list = self.action == "list"
        is_lite = self.request.query_params.get("lite") == "true"

        # 不管是普通列表還是輕量下拉選單，都需要算預估成本
        if is_list or is_lite:
            today = timezone.now().date()
            three_months_ago = today - timedelta(days=90)

            recent_items = PurchaseRequisitionItem.objects.filter(
                material=OuterRef("pk"),
                is_active=True,
                requisition__is_active=True,
                requisition__status="stocked",
                requisition__request_date__gte=three_months_ago,
            ).values("material")

            recent_avg_cost = recent_items.annotate(
                total_qty=Sum("quantity"),
                total_val=Sum(
                    ExpressionWrapper(
                        F("quantity") * F("purchased_price"), output_field=FloatField()
                    )
                ),
            ).values(
                avg_cost=ExpressionWrapper(
                    F("total_val") / F("total_qty"), output_field=FloatField()
                )
            )[:1]

            fallback_latest_cost = (
                PurchaseRequisitionItem.objects.filter(
                    material=OuterRef("pk"),
                    is_active=True,
                    requisition__is_active=True,
                    requisition__status="stocked",
                )
                .order_by("-requisition__request_date", "-id")
                .values("purchased_price")[:1]
            )

            cost_annotation = Coalesce(
                Subquery(recent_avg_cost, output_field=FloatField()),
                Subquery(fallback_latest_cost, output_field=FloatField()),
                0.0,
                output_field=FloatField(),
            )

            queryset = queryset.annotate(annotated_estimated_cost=cost_annotation)
            annotated_material_qs = Material.objects.filter(is_active=True).annotate(
                annotated_estimated_cost=cost_annotation
            )

            active_ingredients_prefetch = Prefetch(
                "material_ingredients",
                queryset=MaterialIngredient.objects.filter(
                    is_active=True
                ).select_related("ingredient"),
            )

            active_snapshots_prefetch = Prefetch(
                "nutrition_snapshots",
                queryset=NutritionSnapshot.objects.filter(is_active=True)
                .select_related("created_by", "reviewed_by")
                .order_by("-created_at"),
            )

            if is_lite:
                queryset = queryset.prefetch_related(
                    active_ingredients_prefetch,
                    Prefetch("main_product__child", queryset=annotated_material_qs),
                    Prefetch(
                        "main_product__child__main_product__child",
                        queryset=annotated_material_qs,
                    ),
                )
            else:
                queryset = queryset.prefetch_related(
                    "product_profiles",
                    active_ingredients_prefetch,
                    active_snapshots_prefetch,
                    Prefetch("main_product__child", queryset=annotated_material_qs),
                    Prefetch(
                        "main_product__child__main_product__child",
                        queryset=annotated_material_qs,
                    ),
                )

        return queryset


class NutritionSnapshotViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = (
        NutritionSnapshot.objects.filter(is_active=True)
        .select_related("material", "created_by", "reviewed_by")
        .order_by("-created_at")
    )
    serializer_class = NutritionSnapshotSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    filterset_fields = ["material", "status"]
    search_fields = ["version_num", "material__name", "material__code"]

    def get_permissions(self):
        return [IsAuthenticated(), IsRDOrReadOnly()]

    @transaction.atomic
    def perform_create(self, serializer):
        today_str = timezone.localtime(timezone.now()).strftime("%Y%m%d")

        # 嚴謹的併發控制，取得當日最大流水號
        last_snap = (
            NutritionSnapshot.objects.select_for_update()
            .filter(version_num__startswith=f"V{today_str}")
            .order_by("-version_num")
            .first()
        )

        sequence = int(last_snap.version_num.split("-")[1]) + 1 if last_snap else 1
        new_version_num = f"V{today_str}-{sequence:03d}"

        serializer.validated_data["version_num"] = new_version_num
        super().perform_create(serializer)

    @action(detail=True, methods=["post"], url_path="review")
    @transaction.atomic
    def review_snapshot(self, request, pk=None):
        """處理研發主管的審核動作 (核准/退回)"""
        user = self.get_valid_user()
        snapshot = self.get_object()

        action_type = request.data.get("action")  # 預期: 'approve' 或 'reject'
        review_note = request.data.get("review_note", "").strip()

        if snapshot.status != "PENDING":
            raise ValidationError("只能審核狀態為「待審核」的快照。")

        if action_type == "approve":
            snapshot.status = "APPROVED"
            action_text = "核准"
        elif action_type == "reject":
            snapshot.status = "REJECTED"
            action_text = "退回"
        else:
            raise ValidationError("未知的審核動作，請傳入 'approve' 或 'reject'。")

        snapshot.reviewed_by = user
        snapshot.reviewed_at = timezone.now()
        snapshot.review_note = review_note
        snapshot.save(
            update_fields=["status", "reviewed_by", "reviewed_at", "review_note"]
        )

        self._record_db_log(
            snapshot,
            user,
            f"{user.last_name}{user.first_name} {action_text}了標籤紀錄 {snapshot.version_num}。備註: {review_note or '無'}",
        )

        return Response(
            {"message": f"已成功{action_text}該標籤內容"}, status=status.HTTP_200_OK
        )

    @action(detail=True, methods=["patch"], url_path="validity")
    @transaction.atomic
    def set_validity(self, request, pk=None):
        """獨立設定/更新快照的使用效期區間"""
        user = self.get_valid_user()
        snapshot = self.get_object()

        valid_from = request.data.get("valid_from")
        valid_until = request.data.get("valid_until")

        # 允許清空日期，所以直接覆蓋 (前端傳空字串或 null 都視為 None)
        snapshot.valid_from = valid_from if valid_from else None
        snapshot.valid_until = valid_until if valid_until else None

        snapshot.save(update_fields=["valid_from", "valid_until"])

        from_str = str(snapshot.valid_from) if snapshot.valid_from else "未指定"
        until_str = str(snapshot.valid_until) if snapshot.valid_until else "永久有效"

        self._record_db_log(
            snapshot,
            user,
            f"{user.last_name}{user.first_name} 更新了標籤紀錄 {snapshot.version_num} 的使用區間: {from_str} ~ {until_str}",
        )

        return Response(
            {"message": "已成功更新標籤使用區間"}, status=status.HTTP_200_OK
        )


class VendorViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = Vendor.objects.filter(is_deleted=False).order_by("-id")
    serializer_class = VendorSerializer

    def get_permissions(self):
        return [IsAuthenticated(), IsRDOrReadOnly()]

    @action(detail=False, methods=["get"], url_path="search")
    def get_vendor_by_code(self, request):
        vendor_code = request.query_params.get("q", "").strip()
        vendor = None
        if vendor_code:
            vendor = Vendor.objects.filter(is_deleted=False, code=vendor_code).first()

        if not vendor:
            return Response({"message": "no data"}, status=status.HTTP_200_OK)

        return Response(self.serializer_class(vendor).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["get"], url_path="historical_records")
    def historical_records(self, request, pk=None):
        """取得指定客戶的歷史訂購與出貨紀錄"""
        vendor = self.get_object()

        co_qs = (
            CustomerOrder.objects.filter(
                deleted_at__isnull=True, customer_info__code=vendor.code
            )
            .select_related("product", "mrp")
            .order_by("-order_date")
        )

        dn_qs = (
            DeliveryNote.objects.filter(is_active=True, customer_info__code=vendor.code)
            .select_related("production_order__product")
            .order_by("-note_date")
        )

        # 🌟 修正：透過中介表取得 PRODUCT 與對應包裝單號的 mapping
        active_relations = ProductPackageOrderRelation.objects.filter(
            is_active=True
        ).select_related("package_order")
        pack_order_map = {
            rel.product_id: rel.package_order.order_number
            for rel in active_relations
            if rel.package_order
        }

        history = []

        for co in co_qs:
            prod_id = co.product.id if co.product else None
            pack_order_num = pack_order_map.get(prod_id, "-") if prod_id else "-"

            po_number = co.mrp.mrp_id if co.mrp else co.order_number

            history.append(
                {
                    "type": "ORDER",
                    "date": co.order_date.strftime("%Y-%m-%d") if co.order_date else "",
                    "number": po_number,
                    "product_id": prod_id,
                    "product_name": co.product.name if co.product else "",
                    "product_code": co.product.code if co.product else "",
                    "package_order_number": pack_order_num,
                    "spec": co.spec,
                    "quantity": float(co.quantity) if co.quantity else 0,
                    "unit": co.unit,
                    "price": float(co.unit_price) if co.unit_price else 0,
                }
            )

        for dn in dn_qs:
            prod = (
                dn.production_order.product
                if dn.production_order and dn.production_order.product
                else None
            )
            prod_id = prod.id if prod else None
            pack_order_num = pack_order_map.get(prod_id, "-") if prod_id else "-"

            po_number = (
                dn.production_order.order_number
                if dn.production_order
                else dn.note_number
            )

            history.append(
                {
                    "type": "DELIVERY",
                    "date": dn.note_date.strftime("%Y-%m-%d") if dn.note_date else "",
                    "number": po_number,
                    "product_id": prod_id,
                    "product_name": prod.name if prod else "",
                    "product_code": prod.code if prod else "",
                    "package_order_number": pack_order_num,
                    "spec": dn.spec,
                    "quantity": float(dn.quantity) if dn.quantity else 0,
                    "unit": dn.unit,
                    "price": float(dn.sales_price) if dn.sales_price else 0,
                }
            )

        history.sort(key=lambda x: x["date"], reverse=True)

        return Response(history, status=status.HTTP_200_OK)


class MaterialProviderViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = MaterialProvider.objects.filter(is_active=True).order_by("-id")
    serializer_class = MaterialProviderSerializer

    def get_permissions(self):
        return [IsAuthenticated(), IsRDOrReadOnly()]


class BatchInventoryViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = BatchInventory.objects.filter(is_active=True).order_by("-id")
    serializer_class = BatchInventorySerializer

    def get_permissions(self):
        # return [IsAuthenticated(), IsAdminOrEmployerOrReadOnly()]
        return [IsAuthenticated()]

    def get_queryset(self):
        include_inactive = str(
            self.request.query_params.get("include_inactive") or ""
        ).lower() in ["true", "1", "yes"]
        base_qs = (
            BatchInventory.objects.all()
            if include_inactive
            else BatchInventory.objects.filter(is_active=True)
        )

        provider_id = self.request.query_params.get(
            "material_provider"
        ) or self.request.query_params.get("material_provider_id")
        if provider_id:
            base_qs = base_qs.filter(
                source_pr_item__material_provider_id=provider_id
            ).exclude(material__type__in=["PRODUCTION", "SEMI"])

        logs_prefetch = Prefetch(
            "logs",
            queryset=BatchInventoryLog.objects.select_related("user").order_by(
                "-created_at", "-id"
            ),
        )
        return (
            base_qs.select_related("material", "source_pr_item__requisition")
            .prefetch_related(logs_prefetch)
            .order_by("-id")
        )

    @action(detail=False, methods=["get"], url_path="active_usage")
    def active_usage(self, request):
        """
        根據 batch_number（可選帶 batch_id）查詢目前有使用該批號的 pending MRP 與未完工 ProductionOrder。
        """
        batch_number = str(request.query_params.get("batch_number") or "").strip()
        batch_id = str(request.query_params.get("batch_id") or "").strip()

        if not batch_number and not batch_id:
            return Response(
                {"error": "必須提供 batch_number 參數"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        target_batch = None
        if batch_id:
            target_batch = self.get_queryset().filter(pk=batch_id).first()
        if not target_batch and batch_number:
            target_batch = self.get_queryset().filter(batch_number=batch_number).first()

        probe_batch = target_batch or BatchInventory(
            id=int(batch_id) if batch_id.isdigit() else None,
            batch_number=batch_number,
        )
        usage = probe_batch.get_active_usage(include_tuple=True)

        return Response(
            {
                "batch_number": batch_number
                or (target_batch.batch_number if target_batch else ""),
                "has_active_usage": usage["has_active_usage"],
                "affected_mrps": usage["affected_mrps"],
                "affected_production_orders": usage["affected_production_orders"],
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="dispose")
    @transaction.atomic
    def dispose(self, request, pk=None):
        """
        批號處置：報廢 (SCRAP)、歸零 (ZERO)、停用 (DISABLE)
        若該批號有被使用於 pending 的 MRP 或未完工且啟用中的 ProductionOrder，則阻擋並回傳受影響單號。
        """
        user = self.get_valid_user()
        target_batch = self.get_object()

        action_type = str(request.data.get("action_type") or "").upper().strip()
        valid_actions = {"SCRAP", "ZERO", "DISABLE"}
        if action_type not in valid_actions:
            return Response(
                {
                    "error": "無效的處置類型，僅支援 SCRAP（報廢）、ZERO（歸零）、DISABLE（停用）"
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            batch = BatchInventory.objects.select_for_update().get(pk=target_batch.pk)
            usage = batch.get_active_usage(include_tuple=False)

            if usage["has_active_usage"]:
                return Response(
                    {
                        "error": "此批號目前仍有使用中的 MRP 或未完工生產單，無法執行處置",
                        "affected_mrps": usage["affected_mrps"],
                        "affected_production_orders": usage[
                            "affected_production_orders"
                        ],
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            update_fields = ["disposal_type"]
            batch.disposal_type = action_type

            if action_type == "ZERO":
                batch.remaining_qty = Decimal("0.0000")
                update_fields.append("remaining_qty")
                action_label = "歸零"
            elif action_type == "SCRAP":
                batch.is_active = False
                update_fields.append("is_active")
                action_label = "報廢"
            else:  # DISABLE
                batch.is_active = False
                update_fields.append("is_active")
                action_label = "停用"

            batch.save(update_fields=update_fields)

            self._record_db_log(
                batch,
                user,
                f"{user.last_name}{user.first_name} 對批號 {batch.batch_number} 執行了「{action_label}」處置",
            )

            serializer = self.get_serializer(batch)
            return Response(
                {
                    "message": f"批號 {batch.batch_number} 已完成{action_label}",
                    "data": serializer.data,
                },
                status=status.HTTP_200_OK,
            )
        except Exception as exc:
            raise ValidationError(f"批號處置失敗：{exc!s}")

    @action(detail=False, methods=["get"], url_path="replaceable_batches")
    def replaceable_batches(self, request):
        """
        取得特定物料可用來替換的批號清單
        需傳入 material_id，並可選傳入 required_qty 以過濾庫存足夠的批號，
        並可用 exclude_batch 排除目前正在使用的批號
        """
        material_id = request.query_params.get("material_id")
        required_qty = request.query_params.get("required_qty", 0)
        exclude_batch = request.query_params.get("exclude_batch")

        if not material_id:
            return Response(
                {"error": "必須提供 material_id 參數"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            req_qty_val = Decimal(str(required_qty))
        except InvalidOperation:
            req_qty_val = Decimal(0)

        queryset = self.get_queryset().filter(
            material_id=material_id, remaining_qty__gte=req_qty_val, remaining_qty__gt=0
        )

        if exclude_batch:
            queryset = queryset.exclude(batch_number=exclude_batch)

        queryset = queryset.order_by("received_date", "id")

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="adjustment")
    @transaction.atomic
    def inventory_adjustment(self, request):
        user = self.get_valid_user()
        payload = request.data
        valid_choices = [choice[0] for choice in BatchInventory.ADJUSTMENT_CHOICES]
        updated_inventories = []

        for item in payload:
            batch_number = item.get("batch_number")
            adjustment_type = item.get("adjustment_type", "")
            adjustment_qty = item.get("adjustment_qty", 0)
            adjustment_code = adjustment_type.upper()

            if not batch_number or adjustment_code not in valid_choices:
                return Response(
                    {"message": "Invalid data"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                inventory = BatchInventory.objects.get(batch_number=batch_number)
                old_type = (
                    inventory.get_adjustment_type_display()
                    if inventory.get_adjustment_type_display()
                    else "無指定"
                )

                inventory.adjustment_type = adjustment_code
                inventory.adjustment_qty = adjustment_qty
                inventory.save(update_fields=["adjustment_type", "adjustment_qty"])

                new_type_name = dict(BatchInventory.ADJUSTMENT_CHOICES).get(
                    adjustment_code
                )
                self._record_db_log(
                    inventory,
                    user,
                    f"{user.last_name}{user.first_name} 執行盤點: 狀態由 '{old_type}' 改為 '{new_type_name}'，數量為 {adjustment_qty}",
                )

                updated_inventories.append(inventory)
            except BatchInventory.DoesNotExist:
                return Response(
                    {"message": f"找不到批號為 {batch_number} 的庫存紀錄"},
                    status=status.HTTP_404_NOT_FOUND,
                )

        serializer = self.get_serializer(updated_inventories, many=True)
        return Response(
            {
                "message": f"成功更新 {len(updated_inventories)} 筆盤點狀態",
                "data": serializer.data,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=False, methods=["get"], url_path="trace")
    def trace_materials(self, request):
        keyword = request.query_params.get("q", "").strip()

        if not keyword:
            return Response(
                {"error": "請提供批號 (batch_number) 或原物料名稱 (name) 進行追溯"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # 1. 找出受波及的批號庫存
        batches = BatchInventory.objects.filter(
            Q(batch_number__icontains=keyword) | Q(material__name__icontains=keyword)
        ).select_related("material")

        if not batches.exists():
            return Response(
                {"message": "找不到對應的批號或物料資訊"},
                status=status.HTTP_404_NOT_FOUND,
            )

        results = []

        for batch in batches:
            batch_num = batch.batch_number

            # ---------------------------------------------------------
            # 2. 追溯生產單與客戶流向 (向下追溯)
            # ---------------------------------------------------------
            candidate_pos = (
                ProductionOrder.objects.annotate(
                    materials_text=Cast("materials_info", output_field=CharField())
                )
                .filter(materials_text__icontains=batch_num, is_active=True)
                .select_related("product")
                .prefetch_related("delivery_notes")
            )

            orders = []

            for po in candidate_pos:
                materials = po.materials_info or []
                is_used = False
                used_qty = 0.0
                unit = ""

                # 🌟 新增：用來收集這張生產單對「這個原料」真正使用了哪些批號
                used_batch_numbers = []

                for mat in materials:
                    # 確保只針對我們正在追溯的這支原料進行統計
                    if mat.get("code") == batch.material.code:
                        mat_batches = mat.get("batches", [])
                        for b in mat_batches:
                            used_val = b.get("used", "")
                            if used_val:
                                try:
                                    val = float(used_val)
                                    if val > 0:
                                        # 只要用量 > 0，就把該批號加入陣列
                                        used_batch_numbers.append(b.get("batch_number"))

                                        # 如果剛好是這次迴圈的主角 batch_num，則加總數量與標記
                                        if b.get("batch_number") == batch_num:
                                            is_used = True
                                            used_qty += val
                                except (ValueError, TypeError):
                                    pass

                        if is_used and not unit:
                            unit = mat.get("unit", "kg")

                # 確實有使用該批號原料，才列入報表
                if is_used and used_qty > 0:
                    delivery_notes_data = []
                    for dn in po.delivery_notes.all():
                        if not dn.is_active:
                            continue

                        dn_customer = dn.customer_info or {}
                        delivery_notes_data.append(
                            {
                                "note_number": dn.note_number,
                                "note_date": dn.note_date,
                                "customer_code": dn_customer.get("code", ""),
                                "customer_name": dn_customer.get("name", ""),
                                "quantity": float(dn.quantity) if dn.quantity else 0,
                                "unit": dn.unit or "kg",
                                "spec": dn.spec or "",
                                "batch_number": dn.batch_number or "",
                            }
                        )

                    po_vendor = po.vendor_info or {}
                    orders.append(
                        {
                            "order_number": po.order_number,
                            "order_created_at": po.created_at.strftime("%Y-%m-%d"),
                            "parent_id": po.parent_id,
                            "product_code": po.product.code,
                            "product_name": po.product.name,
                            "product_spec": po.product.unit,
                            "used_qty": used_qty,
                            "unit": unit,
                            "actual_qty": float(po.actual_qty) if po.actual_qty else 0,
                            "target_qty": float(po.target_qty) if po.target_qty else 0,
                            "po_vendor_info": {
                                "code": po_vendor.get("code", ""),
                                "name": po_vendor.get("name", ""),
                                "phone": po_vendor.get("phone", ""),
                                "address": po_vendor.get("address", ""),
                            },
                            "used_batch_numbers": used_batch_numbers,  # 🌟 將收集到的批號陣列放入
                            "delivery_notes": delivery_notes_data,
                        }
                    )

            # ---------------------------------------------------------
            # 3. 追溯物料需求單 MRP
            # ---------------------------------------------------------
            candidate_mrps = MaterialRequirementPlan.objects.annotate(
                batch_text=Cast("batch_inventory_info", output_field=CharField())
            ).filter(batch_text__icontains=batch_num, is_active=True)

            mrps = []
            for mrp in candidate_mrps:
                inv_info = mrp.batch_inventory_info or []
                is_used = False
                used_qty = 0.0
                unit = ""

                # 🌟 新增：收集 MRP 中對「這個原料」預計使用的所有批號
                used_batch_numbers = []

                for mat in inv_info:
                    if mat.get("code") == batch.material.code:
                        mat_batches = mat.get("batches", [])
                        for b in mat_batches:
                            used_val = b.get("used", "")
                            if used_val:
                                try:
                                    val = float(used_val)
                                    if val > 0:
                                        used_batch_numbers.append(b.get("batch_number"))

                                        if b.get("batch_number") == batch_num:
                                            is_used = True
                                            used_qty += val
                                except (ValueError, TypeError):
                                    pass

                        if is_used and not unit:
                            unit = mat.get("unit", "kg")

                if is_used and used_qty > 0:
                    mrps.append(
                        {
                            "mrp_id": mrp.mrp_id,
                            "used_qty": used_qty,
                            "unit": unit,
                            "used_batch_numbers": used_batch_numbers,  # 🌟 將收集到的批號陣列放入
                        }
                    )

            # ---------------------------------------------------------
            # 4. 彙整結果
            # ---------------------------------------------------------
            results.append(
                {
                    "batch_id": batch.id,
                    "batch_number": batch.batch_number,
                    "material_code": batch.material.code,
                    "material_name": batch.material.name,
                    "remaining_qty": float(batch.remaining_qty),
                    "received_date": batch.received_date.strftime("%Y-%m-%d")
                    if batch.received_date
                    else None,
                    "expiration_date": batch.expiration_date.strftime("%Y-%m-%d")
                    if batch.expiration_date
                    else None,
                    "trace_details": {
                        "mrps": mrps,
                        "orders": orders,
                    },
                }
            )

        return Response(results, status=status.HTTP_200_OK)


class BOMViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = (
        BOM.objects.filter(is_active=True)
        .select_related("parent", "child")
        .order_by("-id")
    )

    serializer_class = BOMSerializer

    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    filterset_fields = ["parent__code", "parent__type", "child__code", "child__type"]
    search_fields = ["parent__name", "parent__code", "child__name", "child__code"]

    def get_permissions(self):
        return [IsAuthenticated(), IsRDOrReadOnly()]

    @transaction.atomic
    def perform_destroy(self, instance):
        parent_mat = instance.parent
        super().perform_destroy(instance)

        if parent_mat:
            parent_mat.recalculate_from_ingredients()

    @action(detail=False, methods=["get"], url_path="mapping")
    def mapping(self, request):
        import math

        relations = ProductPackageOrderRelation.objects.filter(is_active=True).values(
            "product_id", "semi_material_id"
        )
        product_to_semi = {
            str(r["product_id"]): str(r["semi_material_id"])
            for r in relations
            if r["product_id"]
        }

        # 2. 拉出所有物料的 Annotated 成本
        today = timezone.now().date()
        three_months_ago = today - timedelta(days=90)

        recent_items = PurchaseRequisitionItem.objects.filter(
            material=OuterRef("pk"),
            is_active=True,
            requisition__is_active=True,
            requisition__status="stocked",
            requisition__request_date__gte=three_months_ago,
        ).values("material")

        recent_avg_cost = recent_items.annotate(
            total_qty=Sum("quantity"),
            total_val=Sum(
                ExpressionWrapper(
                    F("quantity") * F("purchased_price"), output_field=FloatField()
                )
            ),
        ).values(
            avg_cost=ExpressionWrapper(
                F("total_val") / F("total_qty"), output_field=FloatField()
            )
        )[:1]

        fallback_latest_cost = (
            PurchaseRequisitionItem.objects.filter(
                material=OuterRef("pk"),
                is_active=True,
                requisition__is_active=True,
                requisition__status="stocked",
            )
            .order_by("-requisition__request_date", "-id")
            .values("purchased_price")[:1]
        )

        cost_annotation = Coalesce(
            Subquery(recent_avg_cost, output_field=FloatField()),
            Subquery(fallback_latest_cost, output_field=FloatField()),
            0.0,
            output_field=FloatField(),
        )

        # 抓出所有有效物料，並預先載入第一層 BOM
        all_materials = (
            Material.objects.filter(is_active=True)
            .annotate(annotated_estimated_cost=cost_annotation)
            .prefetch_related("main_product")
        )

        # 建立快查字典
        mat_dict = {m.id: m for m in all_materials}
        cost_cache = {}

        # 🌟 記憶體級別的精準成本計算，徹底消滅 N+1
        def calculate_cost_in_memory(mat_id):
            if mat_id in cost_cache:
                return cost_cache[mat_id]

            mat = mat_dict.get(mat_id)
            if not mat:
                return 0

            if mat.type == "PRODUCT":
                semi_id = product_to_semi.get(str(mat.id))
                if semi_id:
                    cost = calculate_cost_in_memory(int(semi_id))
                    cost_cache[mat.id] = math.ceil(cost)
                    return cost_cache[mat.id]
                cost_cache[mat.id] = 0
                return 0

            if mat.type == "SEMI":
                boms = [bom for bom in mat.main_product.all() if bom.is_active]
                if not boms:
                    cost_cache[mat.id] = 0
                    return 0

                total_cost = sum(
                    calculate_cost_in_memory(bom.child_id)
                    * float(bom.quantity_required)
                    for bom in boms
                )
                base_qty = float(boms[0].base_quantity)
                cost = math.ceil(total_cost / base_qty) if base_qty > 0 else 0
                cost_cache[mat.id] = cost
                return cost

            # RAW / PACK: 無條件進位
            raw_cost = math.ceil(getattr(mat, "annotated_estimated_cost", 0) or 0)
            cost_cache[mat.id] = raw_cost
            return raw_cost

        # 遞迴展開所有配方
        def get_expanded_boms(mat_id, current_ratio=1.0):
            results = []
            mat = mat_dict.get(mat_id)
            if not mat:
                return results

            for bom in mat.main_product.all():
                if not bom.is_active:
                    continue

                child = mat_dict.get(bom.child_id)
                if not child:
                    continue

                base_qty = float(bom.base_quantity) if bom.base_quantity else 1.0
                req_qty = float(bom.quantity_required) if bom.quantity_required else 0.0

                step_ratio = (req_qty / base_qty) if base_qty > 0 else 0
                acc_ratio = current_ratio * step_ratio

                if child.type == "SEMI":
                    results.extend(get_expanded_boms(child.id, acc_ratio))
                elif child.type not in ["PACK", "STICKER", "OTHER", "PRODUCT"]:
                    # 取得這支原料算完無條件進位的單位成本
                    raw_cost = calculate_cost_in_memory(child.id)
                    results.append(
                        {
                            "childCode": child.code,
                            "childName": child.name,
                            "childUnit": child.unit,
                            "cost": raw_cost,
                            "qty": acc_ratio,
                            "total_cost": raw_cost
                            * acc_ratio,  # 前端無腦加總用的精準浮點數
                        }
                    )
            return results

        # 3. 生成 SEMI 到 展開後 BOMs 的字典
        semi_to_boms = {}
        for mat_id, mat in mat_dict.items():
            if mat.type == "SEMI":
                raw_items = get_expanded_boms(mat_id, 1.0)

                # 合併相同的原料
                merged = {}
                for item in raw_items:
                    code = item["childCode"]
                    if code in merged:
                        merged[code]["qty"] += item["qty"]
                        merged[code]["total_cost"] += item["total_cost"]
                    else:
                        merged[code] = item.copy()

                semi_to_boms[str(mat_id)] = list(merged.values())

        return Response(
            {"product_to_semi": product_to_semi, "semi_to_boms": semi_to_boms},
            status=status.HTTP_200_OK,
        )


class PurchaseRequisitionViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    serializer_class = PurchaseRequisitionSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        active_items_prefetch = Prefetch(
            "items",
            queryset=PurchaseRequisitionItem.objects.filter(
                is_active=True
            ).prefetch_related("generated_batches"),
        )

        queryset = PurchaseRequisition.objects.filter(is_active=True).prefetch_related(
            active_items_prefetch, "invoices"
        )

        if self.action == "list":
            today = timezone.now().date()
            start_date_str = self.request.query_params.get("start_date")
            end_date_str = self.request.query_params.get("end_date")
            unpaid_only = self.request.query_params.get("unpaid_only")

            if start_date_str:
                queryset = queryset.filter(request_date__gte=start_date_str)
            if end_date_str:
                queryset = queryset.filter(request_date__lte=end_date_str)
            if not start_date_str and not end_date_str:
                two_weeks_ago = today - timedelta(days=365)
                queryset = queryset.filter(request_date__range=[two_weeks_ago, today])

            if unpaid_only == "true":
                queryset = queryset.annotate(
                    calc_grand_total=Sum(
                        ExpressionWrapper(
                            F("items__quantity") * F("items__purchased_price"),
                            output_field=DecimalField(),
                        )
                    )
                ).filter(
                    calc_grand_total__gt=Coalesce(F("paid_amount"), Decimal("0.00"))
                )

        return queryset.order_by("-created_at")

    @action(detail=False, methods=["get"], url_path="prev_purchase_price")
    def prev_purchase_price(self, request):
        material_id = request.query_params.get("material_id")
        if not material_id:
            return Response(
                {"error": "缺少 material_id 參數"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        latest_item = (
            PurchaseRequisitionItem.objects.filter(
                material_id=material_id,
                is_active=True,
                requisition__is_active=True,
            )
            .select_related("requisition")
            .order_by("-requisition__request_date", "-id")
            .first()
        )

        return Response(
            {
                "latest_price": float(latest_item.purchased_price)
                if latest_item and latest_item.purchased_price is not None
                else None,
            },
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def perform_create(self, serializer):
        user = self.get_valid_user()
        full_username = f"{user.last_name}{user.first_name}"
        items_data = serializer.validated_data.pop("items", [])
        invoices_payload = serializer.validated_data.pop("invoices_payload", [])

        super().perform_create(serializer)
        instance = serializer.instance

        created_items = []
        for item_data in items_data:
            created_items.append(
                PurchaseRequisitionItem.objects.create(
                    requisition=instance, **item_data
                )
            )

        item_by_id = {it.id: it for it in created_items}
        item_by_name = {
            it.material_name: it for it in created_items if it.material_name
        }
        done_item_ids = set()

        for inv_data in invoices_payload:
            inv_items = inv_data.pop("items", [])
            inv_data.pop("requisitions", None)
            invoice = PurchaseInvoice.objects.create(created_by=user, **inv_data)
            invoice.requisitions.set([instance])

            for inv_item in inv_items:
                pr_item_obj = inv_item.get("pr_item")
                if not pr_item_obj and inv_item.get("item_name"):
                    pr_item_obj = item_by_name.get(inv_item.get("item_name"))
                if pr_item_obj and pr_item_obj.id in item_by_id:
                    inv_item["pr_item"] = item_by_id[pr_item_obj.id]
                    done_item_ids.add(pr_item_obj.id)
                PurchaseInvoiceItem.objects.create(invoice=invoice, **inv_item)

            PurchaseInvoiceLog.objects.create(
                invoice=invoice,
                user=user,
                action_detail=f"{full_username} 建立了進貨發票 {invoice.invoice_number} (透過請購單 #{instance.id})",
            )

        if done_item_ids:
            PurchaseRequisitionItem.objects.filter(
                id__in=done_item_ids, requisition=instance
            ).update(is_done=True)

    @transaction.atomic
    def perform_update(self, serializer):
        user = self.get_valid_user()
        full_username = f"{user.last_name}{user.first_name}"
        items_data = serializer.validated_data.pop("items", None)
        invoices_payload = serializer.validated_data.pop("invoices_payload", None)

        super().perform_update(serializer)
        instance = serializer.instance

        active_items_map = {
            item.id: item for item in instance.items.filter(is_active=True)
        }
        item_by_name = {
            item.material_name: item
            for item in active_items_map.values()
            if item.material_name
        }

        if items_data is not None:
            incoming_item_ids = []

            for item_data in items_data:
                item_id = item_data.get("id")
                if item_id and item_id in active_items_map:
                    item_instance = active_items_map[item_id]
                    for attr, value in item_data.items():
                        setattr(item_instance, attr, value)
                    item_instance.save()
                    incoming_item_ids.append(item_instance.id)
                else:
                    item_data.pop("id", None)
                    new_item = PurchaseRequisitionItem.objects.create(
                        requisition=instance, **item_data
                    )
                    active_items_map[new_item.id] = new_item
                    if new_item.material_name:
                        item_by_name[new_item.material_name] = new_item
                    incoming_item_ids.append(new_item.id)

            for item_id, item_instance in list(active_items_map.items()):
                if item_id not in incoming_item_ids:
                    item_instance.is_active = False
                    item_instance.save(update_fields=["is_active"])
                    active_items_map.pop(item_id, None)

        if invoices_payload is not None:
            done_item_ids = set()

            for inv_data in invoices_payload:
                inv_id = inv_data.get("id")
                inv_number = inv_data.get("invoice_number", "").strip()
                inv_items = inv_data.pop("items", [])
                inv_data.pop("requisitions", None)

                invoice = None
                if inv_id:
                    invoice = PurchaseInvoice.objects.filter(
                        id=inv_id, is_active=True
                    ).first()
                elif inv_number:
                    invoice = PurchaseInvoice.objects.filter(
                        invoice_number=inv_number, is_active=True
                    ).first()

                if invoice:
                    for attr, value in inv_data.items():
                        setattr(invoice, attr, value)
                    invoice.save()
                    invoice.requisitions.add(instance)

                    existing_inv_items = {
                        it.id: it for it in invoice.items.filter(is_active=True)
                    }
                    kept_inv_item_ids = set()

                    for inv_item in inv_items:
                        pr_item_obj = inv_item.get("pr_item")
                        if not pr_item_obj and inv_item.get("item_name"):
                            pr_item_obj = item_by_name.get(inv_item.get("item_name"))
                        if pr_item_obj:
                            inv_item["pr_item"] = pr_item_obj
                            if pr_item_obj.requisition_id == instance.id:
                                done_item_ids.add(pr_item_obj.id)

                        sub_id = inv_item.get("id")
                        if sub_id and sub_id in existing_inv_items:
                            sub_obj = existing_inv_items[sub_id]
                            for attr, value in inv_item.items():
                                setattr(sub_obj, attr, value)
                            sub_obj.save()
                            kept_inv_item_ids.add(sub_obj.id)
                        else:
                            inv_item.pop("id", None)
                            new_sub = PurchaseInvoiceItem.objects.create(
                                invoice=invoice, **inv_item
                            )
                            kept_inv_item_ids.add(new_sub.id)

                    for sub_id, sub_obj in existing_inv_items.items():
                        if sub_id not in kept_inv_item_ids:
                            sub_obj.is_active = False
                            sub_obj.save(update_fields=["is_active"])

                    PurchaseInvoiceLog.objects.create(
                        invoice=invoice,
                        user=user,
                        action_detail=f"{full_username} 更新了進貨發票 {invoice.invoice_number} (透過請購單 #{instance.id})",
                    )
                else:
                    inv_data.pop("id", None)
                    invoice = PurchaseInvoice.objects.create(
                        created_by=user, **inv_data
                    )
                    invoice.requisitions.add(instance)
                    for inv_item in inv_items:
                        pr_item_obj = inv_item.get("pr_item")
                        if not pr_item_obj and inv_item.get("item_name"):
                            pr_item_obj = item_by_name.get(inv_item.get("item_name"))
                        if pr_item_obj:
                            inv_item["pr_item"] = pr_item_obj
                            if pr_item_obj.requisition_id == instance.id:
                                done_item_ids.add(pr_item_obj.id)
                        inv_item.pop("id", None)
                        PurchaseInvoiceItem.objects.create(invoice=invoice, **inv_item)

                    PurchaseInvoiceLog.objects.create(
                        invoice=invoice,
                        user=user,
                        action_detail=f"{full_username} 建立了進貨發票 {invoice.invoice_number} (透過請購單 #{instance.id})",
                    )

            if done_item_ids:
                PurchaseRequisitionItem.objects.filter(
                    id__in=done_item_ids, requisition=instance
                ).update(is_done=True)

        removed_invoice_ids = self.request.data.get("removed_invoice_ids", [])
        if removed_invoice_ids:
            reset_pr_item_ids = set()
            reset_item_names = set()

            for rem_id in removed_invoice_ids:
                invoice = PurchaseInvoice.objects.filter(
                    id=rem_id, is_active=True
                ).first()
                if not invoice:
                    continue

                # 1. 收集該發票對應的請購明細 ID 與品名
                active_inv_items = invoice.items.filter(is_active=True)
                for inv_it in active_inv_items:
                    if inv_it.pr_item_id:
                        reset_pr_item_ids.add(inv_it.pr_item_id)
                    elif inv_it.item_name:
                        reset_item_names.add(inv_it.item_name)

                # 2. 將發票明細與發票主檔全部設為 is_active=False，並移除關聯
                active_inv_items.update(is_active=False)
                invoice.requisitions.remove(instance)
                invoice.is_active = False
                invoice.save(update_fields=["is_active"])

                PurchaseInvoiceLog.objects.create(
                    invoice=invoice,
                    user=user,
                    action_detail=f"{full_username} 移除了進貨發票 {invoice.invoice_number} (從請購單 #{instance.id})，已停用發票並還原對應品項狀態",
                )

            target_reset_qs = PurchaseRequisitionItem.objects.filter(
                requisition=instance, is_active=True
            ).filter(
                Q(id__in=reset_pr_item_ids) | Q(material__name__in=reset_item_names)
            )
            target_reset_qs.update(is_done=False)


class DeliveryNoteFilter(filters.FilterSet):
    production_order_id = filters.NumberFilter(field_name="production_order_id")
    customer_tax_id = filters.CharFilter(
        field_name="customer_info__tax_id", lookup_expr="exact"
    )
    customer_code = filters.CharFilter(
        field_name="customer_info__code", lookup_expr="exact"
    )
    customer_name = filters.CharFilter(
        field_name="customer_info__name", lookup_expr="icontains"
    )

    # 支援時間區間
    note_date__gte = filters.DateFilter(field_name="note_date", lookup_expr="gte")
    note_date__lte = filters.DateFilter(field_name="note_date", lookup_expr="lte")

    # 未沖銷單據篩選
    unpaid_only = filters.BooleanFilter(method="filter_unpaid_only")

    class Meta:
        model = DeliveryNote
        fields = ["note_number", "note_date"]

    def filter_unpaid_only(self, queryset, name, value):
        if value:
            # grand_total 大於 paid_amount 則代表尚有欠款
            return queryset.filter(
                grand_total__gt=Coalesce(F("paid_amount"), Decimal("0.00"))
            )
        return queryset


class DeliveryNoteViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = DeliveryNote.objects.filter(is_active=True).order_by("-id")
    serializer_class = DeliveryNoteSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    filterset_class = DeliveryNoteFilter
    search_fields = ["note_number"]

    def get_permissions(self):
        return [IsAuthenticated()]
        # return [IsAuthenticated(), IsAdminOrEmployerOrReadOnly()]

    @action(detail=True, methods=["post"], url_path="goods_movement")
    @transaction.atomic
    def goods_movement(self, request, pk=None):
        """
        處理銷貨單的貨品異動（退貨或折讓）
        - 記錄異動類型、退貨品項、退貨細節、異動日期
        - 退貨細節僅作紀錄使用，不強制依賴總重計算
        """
        note = self.get_object()
        return_type = request.data.get("return_type") or "RETURN"
        return_items = request.data.get("return_items", [])
        return_detail = (request.data.get("return_detail") or "").strip()
        return_date_raw = request.data.get("return_date")
        return_amount_raw = request.data.get("return_amount", 0)
        return_qty_raw = request.data.get("return_qty", 0)

        if return_type not in ["RETURN", "ALLOWANCE"]:
            return Response(
                {"error": "無效的異動類型"}, status=status.HTTP_400_BAD_REQUEST
            )

        if return_items is not None and not isinstance(return_items, list):
            return Response(
                {"error": "退貨品項格式錯誤"}, status=status.HTTP_400_BAD_REQUEST
            )

        if return_date_raw:
            try:
                parsed_return_date = datetime.strptime(
                    str(return_date_raw), "%Y-%m-%d"
                ).date()
            except ValueError:
                return Response(
                    {"error": "異動日期格式錯誤，請使用 YYYY-MM-DD"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            parsed_return_date = timezone.localtime(timezone.now()).date()

        try:
            amt = Decimal(str(return_amount_raw if return_amount_raw != "" else 0))
            qty = Decimal(str(return_qty_raw if return_qty_raw != "" else 0))
        except (InvalidOperation, ValueError, TypeError):
            return Response(
                {"error": "金額格式錯誤"}, status=status.HTTP_400_BAD_REQUEST
            )

        if amt < 0 or qty < 0:
            return Response(
                {"error": "金額不得為負數"}, status=status.HTTP_400_BAD_REQUEST
            )

        note.return_type = return_type
        note.return_items = return_items or []
        note.return_detail = return_detail
        note.return_date = parsed_return_date
        note.return_amount = amt
        note.return_qty = qty
        note.save(
            update_fields=[
                "return_type",
                "return_items",
                "return_detail",
                "return_date",
                "return_amount",
                "return_qty",
            ]
        )

        user = self.get_valid_user()
        action_name = "退貨" if return_type == "RETURN" else "折讓"
        items_summary = (
            ", ".join(
                [
                    str(it.get("name") or it.get("product_name") or it)
                    if isinstance(it, dict)
                    else str(it)
                    for it in (note.return_items or [])
                ]
            )
            or "未指定品項"
        )
        self._record_db_log(
            note,
            user,
            f"{user.last_name}{user.first_name} 對銷貨單 {note.note_number} 執行了{action_name}異動（日期: {parsed_return_date}，品項: {items_summary}，細節: {return_detail or '無'}）",
        )

        serializer = self.get_serializer(note)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @transaction.atomic
    def perform_create(self, serializer):
        user = self.get_valid_user()

        today_str = timezone.localtime(timezone.now()).strftime("%Y%m%d")

        last_note = (
            DeliveryNote.objects.select_for_update()
            .filter(note_number__startswith=today_str)
            .order_by("-note_number")
            .first()
        )

        sequence = 1
        if last_note:
            sequence = int(last_note.note_number[-4:]) + 1

        new_note_number = f"{today_str}{sequence:04d}"

        # 1. 取得該銷貨單對應的生產單與出貨數量
        production_order = serializer.validated_data.get("production_order")
        quantity = serializer.validated_data.get("quantity", Decimal(0))
        batch_number = production_order.order_number

        # 2. 檢查並扣除對應生產批號庫存 (BatchInventory)
        product = production_order.product
        try:
            batch_inv = BatchInventory.objects.select_for_update().get(
                batch_number=batch_number,
                material=product,
                is_active=True,
            )
        except BatchInventory.DoesNotExist:
            raise ValidationError(
                f"找不到對應的生產批號庫存: {batch_number} (物料: {product.name})，無法進行出貨扣庫。"
            )

        if batch_inv.remaining_qty < quantity:
            raise ValidationError(
                f"批號 {batch_number} 庫存不足！當前剩餘: {batch_inv.remaining_qty}，但銷貨數量為: {quantity}"
            )

        batch_inv.remaining_qty -= quantity
        batch_inv.save(update_fields=["remaining_qty"])

        # 3. 儲存銷貨單，並自動帶入對應的 batch_number
        instance = serializer.save(
            created_by=user,
            note_number=new_note_number,
            batch_number=batch_number,
        )

        self._record_db_log(
            instance,
            user,
            f"{user.last_name}{user.first_name} 建立了銷貨單 {new_note_number}，並扣除生產批號 {batch_number} 庫存量: {quantity}",
        )


class CustomerOrderViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = CustomerOrder.objects.filter(deleted_at__isnull=True).order_by("-id")
    serializer_class = CustomerOrderSerializer

    def get_permissions(self):
        return [IsAuthenticated()]
        # return [IsAuthenticated(), IsAdminOrEmployerOrReadOnly()]

    @transaction.atomic
    def perform_create(self, serializer):
        user = self.get_valid_user()
        instance = serializer.save(created_by=user)
        self._record_db_log(
            instance, user, f"{user.last_name}{user.first_name} 建立了客戶訂貨單"
        )

    @action(detail=False, methods=["get"])
    def daily_sequence(self, request):
        """取得今日 訂購單 流水號的下一個可用號碼"""
        today_str = timezone.localtime(timezone.now()).strftime("%Y%m%d")
        prefix = f"CO{today_str}"

        ons = CustomerOrder.objects.filter(order_number__startswith=prefix).values_list(
            "order_number", flat=True
        )

        max_seq = 0
        for oid in ons:
            suffix = oid[len(prefix) :]
            seq_str = suffix.split("-")[0]

            if seq_str.isdigit():
                max_seq = max(max_seq, int(seq_str))

        return Response({"sequence": max_seq + 1, "prefix": prefix})

    def list(self, request, *args, **kwargs):
        queryset = self.get_queryset()
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)


class TraceViewSet(viewsets.ViewSet):
    """
    取得特定異常物料的回收計畫書核心指標
    """

    def get_permissions(self):
        return [IsAuthenticated()]

    @action(detail=False, methods=["get"])
    def recall_report(self, request):
        material_id = request.query_params.get("material_id")

        if not material_id:
            return Response(
                {"error": "必須提供 material_id"}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            material = Material.objects.get(id=material_id)
        except Material.DoesNotExist:
            return Response({"error": "找不到該物料"}, status=status.HTTP_404_NOT_FOUND)

        # ---------------------------------------------------------
        # 1. 取得「尚未使用原料總量」 (異常原料在庫總量)
        # ---------------------------------------------------------
        unused_raw_agg = BatchInventory.objects.filter(
            material=material, is_active=True
        ).aggregate(total=Sum("remaining_qty"))["total"]

        used_raw_total = Decimal("0.00000")
        unused_raw_total = UtilsFuncService.to_decimal5(unused_raw_agg or 0)

        total_produced_product = Decimal("0.00000")
        total_in_stock_product = Decimal("0.00000")
        total_shipped_product = Decimal("0.00000")

        # ---------------------------------------------------------
        # 2. 向上追溯 (Bottom-Up Trace) - 🚀 deque & 零 N+1 查詢
        # ---------------------------------------------------------
        tainted_material_ids = {material.id}
        queue = deque([material.id])

        while queue:
            # 批次處理：一次把同階層的 ID 彈出，用 1 次 Query 找齊母件
            current_batch = [queue.popleft() for _ in range(len(queue))]

            parent_ids = BOM.objects.filter(
                child_id__in=current_batch, is_active=True
            ).values_list("parent_id", flat=True)

            for parent_id in parent_ids:
                if parent_id not in tainted_material_ids:
                    tainted_material_ids.add(parent_id)
                    queue.append(parent_id)

        # ---------------------------------------------------------
        # 3. 抓取受污染物料家族的生產單與重量轉換係數
        # ---------------------------------------------------------
        tainted_pos = (
            ProductionOrder.objects.filter(
                product_id__in=tainted_material_ids, is_active=True
            )
            .select_related("product")
            .prefetch_related("delivery_notes")
        )

        if tainted_pos.exists():
            # ---------------------------------------------------------
            # 4. 指標計算
            # ---------------------------------------------------------
            for po in tainted_pos:
                # (A) 指標 1: 異常原料投入總量
                materials_info = (
                    po.materials_info if isinstance(po.materials_info, list) else []
                )
                for mat_info in materials_info:
                    if str(mat_info.get("code")) == material.code:
                        for b in mat_info.get("batches", []):
                            used_raw_total += UtilsFuncService.to_decimal5(
                                b.get("used", 0)
                            )

                # (B) 指標 3, 4, 5: 產品相關重量
                # 只有最終成品 (PRODUCT) 才會計入對外通報的回收產品總量
                if po.product.type == "PRODUCT":
                    product_qty_val = (
                        po.actual_qty if po.actual_qty is not None else po.target_qty
                    )
                    total_produced_product += UtilsFuncService.to_decimal5(
                        product_qty_val or 0
                    )

                    po_remaining_batches = po.remaining_qty
                    total_in_stock_product += UtilsFuncService.to_decimal5(
                        po_remaining_batches or 0
                    )

                    po_delivered_batches = po.active_delivered_qty
                    total_shipped_product += UtilsFuncService.to_decimal5(
                        po_delivered_batches or 0
                    )

        # ---------------------------------------------------------
        # 5. 精度強制約束與浮點數誤差吸收
        # ---------------------------------------------------------
        used_raw_total = UtilsFuncService.to_decimal5(used_raw_total)
        total_produced_product = UtilsFuncService.to_decimal5(total_produced_product)
        total_in_stock_product = UtilsFuncService.to_decimal5(total_in_stock_product)
        total_shipped_product = UtilsFuncService.to_decimal5(total_shipped_product)

        # 【浮點數誤差吸收機制】
        total_raw = used_raw_total + unused_raw_total
        if abs(total_raw - total_raw.to_integral_value()) < Decimal("0.0005"):
            corrected_total = total_raw.to_integral_value()
            unused_raw_total = UtilsFuncService.to_decimal5(
                corrected_total - used_raw_total
            )
            # 重算修正後的總量 (等同於進貨總量)
            total_raw = corrected_total

        data = {
            "material_id": material.id,
            "material_name": material.name,
            "material_code": material.code,
            # 回收原料總量 = 異常原料進貨總量(kg)
            "total_raw_recalled": UtilsFuncService.to_decimal5(total_raw),
            # 尚未使用原料總量 = 異常原料在庫總量(kg)
            "unused_raw_total": unused_raw_total,
            # 以下指標已經全部轉換為公斤 (KG)
            "total_produced_product": total_produced_product,
            "total_in_stock_product": total_in_stock_product,
            "total_shipped_product": total_shipped_product,
        }

        return Response(data, status=status.HTTP_200_OK)


class CustomerQuotationViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = (
        CustomerQuotation.objects.filter(is_active=True)
        .prefetch_related(
            Prefetch(
                "items",
                queryset=CustomerQuotationItem.objects.filter(
                    is_active=True
                ).select_related("product"),
            ),
            "customer",
        )
        .order_by("-issue_date", "-id")
    )

    serializer_class = CustomerQuotationSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    filterset_fields = ["status", "customer"]
    search_fields = ["quotation_number", "customer__name"]

    def get_permissions(self):
        return [IsAuthenticated(), IsRDOrReadOnly()]

    @transaction.atomic
    def perform_create(self, serializer):
        today_str = timezone.localtime(timezone.now()).strftime("%Y%m%d")
        last_q = (
            CustomerQuotation.objects.filter(
                quotation_number__startswith=f"Q{today_str}"
            )
            .order_by("-quotation_number")
            .first()
        )

        seq = int(last_q.quotation_number.split("-")[1]) + 1 if last_q else 1
        new_q_number = f"Q{today_str}-{seq:03d}"

        serializer.validated_data["quotation_number"] = new_q_number
        super().perform_create(serializer)

    @transaction.atomic
    def perform_update(self, serializer):
        old_status = self.get_object().status
        new_status = serializer.validated_data.get("status", old_status)

        super().perform_update(serializer)

        instance = serializer.instance
        if old_status != "CONFIRMED" and new_status == "CONFIRMED":
            self._promote_materials_to_prod(instance)

    def _promote_materials_to_prod(self, quotation):
        """推進 BOM 狀態的邏輯"""
        product_ids = [item.product_id for item in quotation.items.all()]
        if not product_ids:
            return

        materials_to_update = set()
        queue = list(product_ids)
        visited = set(product_ids)

        while queue:
            current_id = queue.pop(0)
            materials_to_update.add(current_id)

            child_boms = BOM.objects.filter(
                parent_id=current_id, is_active=True
            ).values_list("child_id", flat=True)
            for child_id in child_boms:
                if child_id not in visited:
                    visited.add(child_id)
                    queue.append(child_id)

        updated_count = Material.objects.filter(
            id__in=materials_to_update, phase="IN_DEV"
        ).update(phase="IN_PROD")

        if updated_count > 0:
            user = self.get_valid_user()
            self._record_db_log(
                quotation,
                user,
                f"系統自動動作：已將 {updated_count} 筆關聯的 IN_DEV 物料推進至 IN_PROD 狀態 單據 #{quotation}",
            )


class ProductProfileViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = (
        ProductProfile.objects.select_related(
            "material", "outer_pack", "inner_pack", "vendor"
        )
        .filter(is_active=True)
        .order_by("-id")
    )

    serializer_class = ProductProfileSerializer

    def get_permissions(self):
        return [IsAuthenticated()]


class MaterialProviderQuotationViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    serializer_class = MaterialProviderQuotationSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = (
            MaterialProviderQuotation.objects.filter(is_active=True)
            .select_related("provider")
            .prefetch_related("items")
        )

        provider_id = self.request.query_params.get("provider_id")
        if provider_id:
            queryset = queryset.filter(provider_id=provider_id)

        return queryset.order_by("-effective_date", "-id")

    @transaction.atomic
    def perform_create(self, serializer):
        user = self.get_valid_user()
        items_data = serializer.validated_data.pop("items", [])
        instance = serializer.save(created_by=user)

        for item_data in items_data:
            MaterialProviderPrice.objects.create(quotation=instance, **item_data)

        self._record_db_log(instance, user, f"新增了 {instance.provider.name} 的報價單")

    @transaction.atomic
    def perform_update(self, serializer):
        user = self.get_valid_user()
        items_data = serializer.validated_data.pop("items", None)
        instance = serializer.save()

        if items_data is not None:
            existing_items = {
                item.id: item for item in instance.items.filter(is_active=True)
            }
            incoming_ids = []

            for item_data in items_data:
                item_id = item_data.get("id")
                if item_id and item_id in existing_items:
                    item_instance = existing_items[item_id]
                    for attr, val in item_data.items():
                        setattr(item_instance, attr, val)
                    item_instance.save()
                    incoming_ids.append(item_instance.id)
                else:
                    item_data.pop("id", None)
                    new_item = MaterialProviderPrice.objects.create(
                        quotation=instance, **item_data
                    )
                    incoming_ids.append(new_item.id)

            for item_id, item_instance in existing_items.items():
                if item_id not in incoming_ids:
                    item_instance.is_active = False
                    item_instance.save(update_fields=["is_active"])

        self._record_db_log(instance, user, f"更新了 {instance.provider.name} 的報價單")


class BatchQCRecordViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    serializer_class = BatchQCRecordSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        # 預先 select_related，避免 N+1 Query 問題
        queryset = (
            BatchQCRecord.objects.filter(is_active=True)
            .select_related("batch", "material", "inspector")
            .order_by("-test_date", "-id")
        )

        # ==========================================
        # 支援多維度檢索 (對應查核人員的需求)
        # ==========================================
        material_id = self.request.query_params.get("material_id")
        batch_id = self.request.query_params.get("batch_id")
        batch_number = self.request.query_params.get("batch_number")
        is_passed = self.request.query_params.get("is_passed")
        start_date = self.request.query_params.get("start_date")
        end_date = self.request.query_params.get("end_date")

        if material_id:
            queryset = queryset.filter(material_id=material_id)

        if batch_id:
            queryset = queryset.filter(batch_id=batch_id)

        if batch_number:
            # 支援模糊搜尋批號 (因應客訴時通常只提供部分批號字串)
            queryset = queryset.filter(batch__batch_number__icontains=batch_number)

        if is_passed is not None:
            is_passed_bool = str(is_passed).lower() in ["true", "1", "t", "y", "yes"]
            queryset = queryset.filter(is_passed=is_passed_bool)

        if start_date:
            queryset = queryset.filter(test_date__gte=start_date)

        if end_date:
            queryset = queryset.filter(test_date__lte=end_date)

        return queryset

    def perform_create(self, serializer):
        user = self.get_valid_user()

        batch = serializer.validated_data.get("batch")
        material = serializer.validated_data.get("material")

        if batch and not material:
            serializer.validated_data["material"] = batch.material

        instance = serializer.save(inspector=user)
        self._record_db_log(
            instance,
            user,
            f"{user.last_name}{user.first_name} 新增了批號 {instance.batch.batch_number} 的品管檢驗紀錄",
        )

    def perform_update(self, serializer):
        user = self.get_valid_user()
        instance = serializer.save()
        self._record_db_log(
            instance,
            user,
            f"{user.last_name}{user.first_name} 更新了批號 {instance.batch.batch_number} 的品管檢驗紀錄",
        )

    def perform_destroy(self, instance):
        user = self.get_valid_user()
        instance.is_active = False
        instance.save(update_fields=["is_active"])
        self._record_db_log(
            instance,
            user,
            f"{user.last_name}{user.first_name} 移除了批號 {instance.batch.batch_number} 的品管檢驗紀錄",
        )


class IngredientViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    serializer_class = IngredientSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    search_fields = ["name", "tfda_code"]

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        return Ingredient.objects.all().order_by("-id")

    def perform_create(self, serializer):
        user = self.get_valid_user()
        instance = serializer.save(created_by=user)
        self._sync_to_raw_material(instance, user)

    def perform_update(self, serializer):
        user = self.get_valid_user()
        super().perform_update(serializer)
        instance = serializer.instance
        self._sync_to_raw_material(instance, user)

    def _sync_to_raw_material(self, ingredient, user):
        """
        當成分 (Ingredient) 帶有 source_material 且為 RAW 時，
        自動將營養標示、過敏原寫回該物料，並建立成分綁定，以共享添加物屬性。
        """
        mat = ingredient.source_material

        # 若沒有來源物料，或來源不是 RAW，則不需要雙向寫回
        if not mat or mat.type != "RAW":
            return

        is_updated = False

        # 1. 同步營養標示與法定過敏原
        if mat.nutrition_fact != ingredient.nutrition_fact:
            mat.nutrition_fact = ingredient.nutrition_fact
            is_updated = True

        if mat.allergen_info != ingredient.allergen_info:
            mat.allergen_info = ingredient.allergen_info
            is_updated = True

        if is_updated:
            mat.save(update_fields=["nutrition_fact", "allergen_info"])
            self._record_db_log(
                mat,
                user,
                f"系統自動動作：因關聯成分「{ingredient.name}」被設定，自動同步其營養標示與過敏原",
            )

        # 2. 自動綁定此 Ingredient，讓 RAW 物料完美繼承法定添加物屬性
        if not MaterialIngredient.objects.filter(
            material=mat, ingredient=ingredient, is_active=True
        ).exists():
            MaterialIngredient.objects.create(
                material=mat, ingredient=ingredient, is_active=True
            )
            self._record_db_log(
                mat,
                user,
                f"系統自動動作：自動綁定關聯成分「{ingredient.name}」以共享其法定添加物屬性",
            )


class AccountingReportViewSet(viewsets.ViewSet):
    """
    會計報表專用 ViewSet (階段一：動態計算應收/應付帳款)
    不更動資料庫，純依賴現有 DeliveryNote 與 PurchaseRequisitionItem 動態計算
    """

    def get_permissions(self):
        return [IsAuthenticated()]

    @action(detail=False, methods=["get"])
    def accumulated_debt(self, request):
        """
        取得各客戶的「累積欠額」
        公式：該客戶歷史總應收 (DeliveryNote) - 該客戶歷史總已收 (PaymentRecord)
        """

        customers = Vendor.objects.filter(is_deleted=False)
        debt_list = []

        for customer in customers:
            # 1. 歷史總應收 (從所有無異常銷貨單加總)
            total_ar = (
                DeliveryNote.objects.filter(
                    is_active=True,
                    customer_info__code=customer.code,
                    return_type__isnull=True,
                ).aggregate(total=Sum("grand_total"))["total"]
                or 0
            )

            # 2. 歷史總已收 (從金流表加總)
            # total_paid = (
            #     PaymentRecord.objects.filter(
            #         is_active=True, partner_type="CUSTOMER", customer=customer
            #     ).aggregate(total=Sum("amount"))["total"]
            #     or 0
            # )

            total_paid = PaymentWriteOff.objects.filter(
                payment_record__is_active=True,
                payment_record__partner_type="CUSTOMER",
                payment_record__customer=customer,
                delivery_note__customer_info__code=customer.code,
            ).exclude(
                delivery_note__return_type__isnull=False,
                delivery_note__return_amount__gt=0,
            ).aggregate(total=Sum("allocated_amount"))["total"] or Decimal("0.00")

            # 3. 算出累積欠額
            debt = float(total_ar) - float(total_paid)

            # 若欠款大於 0 才回傳 (可依需求改為全傳)
            if debt > 0:
                debt_list.append(
                    {
                        "customer_id": customer.id,
                        "customer_name": customer.name,
                        "customer_code": customer.code,
                        "customer_address": customer.address,
                        "customer_tax_id": customer.tax_id,
                        "customer_phone": customer.phone,
                        "total_ar": float(total_ar),
                        "total_paid": float(total_paid),
                        "accumulated_debt": debt,
                    }
                )

        # 依照欠款金額由高到低排序
        debt_list = sorted(debt_list, key=lambda x: x["accumulated_debt"], reverse=True)
        return Response(debt_list, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"])
    def ar_report(self, request):
        """
        應收帳款 (Accounts Receivable) 對帳與單一客戶銷貨單狀態查詢
        1. 月份歸屬規則：無 return_type 時看 delivery_notes.created_at（本地時區 YYYY-MM）；
           有 return_type 時看 return_date（缺省則退回 created_at 本地日期）。
        2. 銷貨單第一列保留原始金額/小計/總計（original_total_amount / original_tax_amount /
           original_grand_total），異動資訊保留 DB 原值並以 is_movement_in_current_period
           標記是否落在目前查詢區間；跨月異動不影響當月金額計算。
        3. 同月份內若有相同單據（note_id / note_number）的異動，會排在一起方便檢視。
        """
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")
        customer_code = request.query_params.get("customer_code")
        payment_status_filter = request.query_params.get("payment_status")

        base_qs = DeliveryNote.objects.filter(is_active=True).select_related(
            "production_order__product"
        )
        if customer_code:
            base_qs = base_qs.filter(customer_info__code=customer_code)

        def _get_created_local(note):
            return timezone.localtime(note.created_at) if note.created_at else None

        def _get_group_month(note):
            if note.return_type:
                if note.return_date:
                    return note.return_date.strftime("%Y-%m")
                c_local = _get_created_local(note)
                return c_local.strftime("%Y-%m") if c_local else "UNKNOWN"
            c_local = _get_created_local(note)
            if c_local:
                return c_local.strftime("%Y-%m")
            return note.note_date.strftime("%Y-%m") if note.note_date else "UNKNOWN"

        def _get_effective_date_str(note):
            if note.return_type:
                if note.return_date:
                    return note.return_date.strftime("%Y-%m-%d")
                c_local = _get_created_local(note)
                return c_local.strftime("%Y-%m-%d") if c_local else ""
            return note.note_date.strftime("%Y-%m-%d") if note.note_date else ""

        # 1. 查詢區間內的銷貨單（以 note_date 為準）
        in_range_notes = list(base_qs.order_by("-note_date", "-id"))
        filtered_notes = []
        for note in in_range_notes:
            n_date_str = note.note_date.strftime("%Y-%m-%d") if note.note_date else ""
            if start_date and n_date_str and n_date_str < start_date:
                continue
            if end_date and n_date_str and n_date_str > end_date:
                continue
            filtered_notes.append(note)

        # 2. 撈出有異動（return_type 存在）且異動日期落在查詢區間內的跨月銷貨單
        movement_in_range_notes = []
        if start_date or end_date:
            mov_candidates = base_qs.filter(return_type__isnull=False).exclude(
                return_type=""
            )
            existing_ids = {n.id for n in filtered_notes}
            for note in mov_candidates.order_by("-return_date", "-id"):
                if note.id in existing_ids:
                    continue
                eff_date_str = _get_effective_date_str(note)
                if start_date and eff_date_str and eff_date_str < start_date:
                    continue
                if end_date and eff_date_str and eff_date_str > end_date:
                    continue
                movement_in_range_notes.append(note)

        ar_data = {}

        def _ensure_customer_bucket(note):
            c_code = note.customer_info.get("code", "")
            c_name = note.customer_info.get("name", "")
            if c_code not in ar_data:
                ar_data[c_code] = {
                    "customer_code": c_code,
                    "customer_name": c_name,
                    "customer_address": note.customer_info.get("address", ""),
                    "customer_tax_id": note.customer_info.get("tax_id", ""),
                    "customer_phone": note.customer_info.get("phone", ""),
                    "customer_should_impose_tax": note.customer_info.get(
                        "should_impose_tax", True
                    ),
                    "total_sales_amount": 0.0,
                    "total_tax_amount": 0.0,
                    "grand_total": 0.0,
                    "total_paid_amount": 0.0,
                    "total_unpaid_amount": 0.0,
                    "delivery_notes": [],
                    "movement_groups": {},
                }
            return ar_data[c_code]

        # 處理 note_date 落在區間內的單據
        for note in filtered_notes:
            eff_date_str = _get_effective_date_str(note)
            group_key = _get_group_month(note)

            # 判斷該單據的異動是否發生在「目前查詢區間」內
            is_movement_in_current_period = bool(note.return_type)
            if is_movement_in_current_period:
                if start_date and eff_date_str and eff_date_str < start_date:
                    is_movement_in_current_period = False
                if end_date and eff_date_str and eff_date_str > end_date:
                    is_movement_in_current_period = False

            # 保留 DB 真實值，不抹成 null / 空值
            effective_return_type = note.return_type
            effective_return_amount = float(note.return_amount or 0)
            effective_return_qty = float(note.return_qty or 0)
            effective_return_items = note.return_items or []
            effective_return_detail = note.return_detail or ""
            effective_return_date = (
                note.return_date.strftime("%Y-%m-%d") if note.return_date else None
            )

            note_status = (
                note.payment_status
                if is_movement_in_current_period
                else (
                    "UNPAID"
                    if (note.paid_amount or Decimal("0.00")) <= 0
                    else (
                        "PAID"
                        if (note.paid_amount or Decimal("0.00"))
                        >= (note.grand_total or Decimal("0.00"))
                        else "PARTIAL"
                    )
                )
            )
            if payment_status_filter and note_status != payment_status_filter:
                continue

            bucket = _ensure_customer_bucket(note)
            c_code = note.customer_info.get("code", "")

            orig_total_amt = float(note.total_amount or 0)
            orig_tax_amt = float(note.tax_amount or 0)
            orig_grand_total = float(note.grand_total or 0)

            # 金額統計僅受「當期內」的異動影響，跨月異動不影響當月金額
            total_amt = orig_total_amt if not is_movement_in_current_period else 0.0
            tax_amt = orig_tax_amt if not is_movement_in_current_period else 0.0

            if is_movement_in_current_period:
                net_grand_total = float(note.net_grand_total)
                paid_amt = float(note.paid_amount or 0) - float(note.return_amount or 0)
                unpaid_amt = 0.0
            else:
                paid_raw = float(note.paid_amount or 0)
                net_grand_total = orig_grand_total
                paid_amt = paid_raw
                unpaid_amt = max(orig_grand_total - paid_raw, 0.0)

            deducted_amt = (
                max(orig_grand_total - net_grand_total, 0.0)
                if is_movement_in_current_period
                else 0.0
            )

            ar_data[c_code]["grand_total"] += net_grand_total
            ar_data[c_code]["total_sales_amount"] += total_amt
            ar_data[c_code]["total_tax_amount"] += tax_amt
            ar_data[c_code]["total_paid_amount"] += paid_amt
            ar_data[c_code]["total_unpaid_amount"] += unpaid_amt

            product_name = (
                note.production_order.product.name
                if note.production_order and note.production_order.product
                else ""
            )
            created_local = _get_created_local(note)
            created_at_str = (
                created_local.strftime("%Y-%m-%d %H:%M:%S") if created_local else ""
            )

            ar_data[c_code]["delivery_notes"].append(
                {
                    "id": note.id,
                    "note_number": note.note_number,
                    "note_date": note.note_date.strftime("%Y-%m-%d")
                    if note.note_date
                    else "",
                    "created_at": created_at_str,
                    "group_month": group_key,
                    "product_name": product_name,
                    "spec": note.spec or "",
                    "quantity": float(note.quantity or 0),
                    "unit": note.unit or "",
                    "sales_price": float(note.sales_price or 0),
                    "original_total_amount": orig_total_amt,
                    "original_tax_amount": orig_tax_amt,
                    "original_grand_total": orig_grand_total,
                    "grand_total": net_grand_total,
                    "paid_amount": paid_amt,
                    "unpaid_amount": unpaid_amt,
                    "payment_status": note_status,
                    "return_type": effective_return_type,
                    "return_amount": effective_return_amount,
                    "deducted_amount": deducted_amt,
                    "return_qty": effective_return_qty,
                    "return_items": effective_return_items,
                    "return_detail": effective_return_detail,
                    "return_date": effective_return_date,
                    "is_movement_in_current_period": is_movement_in_current_period,
                }
            )

            if is_movement_in_current_period:
                bucket["movement_groups"].setdefault(group_key, []).append(
                    {
                        "id": note.id,
                        "note_number": note.note_number,
                        "note_date": note.note_date.strftime("%Y-%m-%d")
                        if note.note_date
                        else "",
                        "created_at": created_at_str,
                        "group_month": group_key,
                        "product_name": product_name,
                        "spec": note.spec or "",
                        "quantity": float(note.quantity or 0),
                        "unit": note.unit or "",
                        "sales_price": float(note.sales_price or 0),
                        "return_type": note.return_type,
                        "return_amount": effective_return_amount,
                        "return_qty": effective_return_qty,
                        "return_items": effective_return_items,
                        "return_detail": effective_return_detail,
                        "return_date": eff_date_str,
                    }
                )

        # 處理隔月發生異動、但原銷貨單 note_date 不在查詢區間內的單據
        for note in movement_in_range_notes:
            bucket = _ensure_customer_bucket(note)
            eff_date_str = _get_effective_date_str(note)
            group_key = _get_group_month(note)
            created_local = _get_created_local(note)
            created_at_str = (
                created_local.strftime("%Y-%m-%d %H:%M:%S") if created_local else ""
            )
            product_name = (
                note.production_order.product.name
                if note.production_order and note.production_order.product
                else ""
            )
            ret_amt = float(note.return_amount or 0)
            if note.return_type == "ALLOWANCE":
                bucket["grand_total"] -= ret_amt

            bucket["movement_groups"].setdefault(group_key, []).append(
                {
                    "id": note.id,
                    "note_number": note.note_number,
                    "note_date": note.note_date.strftime("%Y-%m-%d")
                    if note.note_date
                    else "",
                    "created_at": created_at_str,
                    "group_month": group_key,
                    "product_name": product_name,
                    "spec": note.spec or "",
                    "quantity": float(note.quantity or 0),
                    "unit": note.unit or "",
                    "sales_price": float(note.sales_price or 0),
                    "return_type": note.return_type,
                    "return_amount": ret_amt,
                    "return_qty": float(note.return_qty or 0),
                    "return_items": note.return_items or [],
                    "return_detail": note.return_detail or "",
                    "return_date": eff_date_str,
                }
            )

        result_list = []
        for c_code, row in ar_data.items():
            grouped_list = []
            for g_key, g_items in sorted(
                row["movement_groups"].items(), key=lambda x: x[0]
            ):
                sorted_items = sorted(
                    g_items,
                    key=lambda item: (
                        str(item.get("note_number") or ""),
                        int(item.get("id") or 0),
                    ),
                )
                grouped_list.append({"group_key": g_key, "items": sorted_items})
            row["movement_groups"] = grouped_list
            result_list.append(row)

        return Response(result_list, status=status.HTTP_200_OK)

    @action(detail=False, methods=["get"])
    def ap_report(self, request):
        """
        應付帳款 (Accounts Payable) 對帳查詢
        以 PurchaseRequisitionItem (已入庫請購單) 為基礎，依據時間區間動態加總，
        並帶出每筆明細對應的批號 (batch_numbers) 與彙整關聯批號的退貨/折讓金額。
        """
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")
        provider_id = request.query_params.get("provider_id")

        queryset = (
            PurchaseRequisitionItem.objects.filter(
                is_active=True,
                requisition__status="stocked",
                requisition__is_active=True,
            )
            .select_related("material_provider", "material", "requisition")
            .prefetch_related("generated_batches")
            .order_by("requisition__request_date")
        )

        if start_date:
            queryset = queryset.filter(requisition__request_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(requisition__request_date__lte=end_date)
        if provider_id:
            queryset = queryset.filter(material_provider_id=provider_id)

        ap_data = {}
        seen_batch_ids_by_provider = {}

        for item in queryset:
            p_id = item.material_provider.id if item.material_provider else "UNKNOWN"
            p_name = (
                item.material_provider.name if item.material_provider else "未知廠商"
            )

            if p_id not in ap_data:
                ap_data[p_id] = {
                    "provider_id": p_id,
                    "provider_name": p_name,
                    "grand_total": 0.0,
                    "return_amount": 0.0,
                    "net_grand_total": 0.0,
                    "batch_numbers": [],
                    "items": [],
                }
                seen_batch_ids_by_provider[p_id] = set()

            qty = float(item.quantity or 0)
            price = float(item.purchased_price or 0)
            item_total = qty * price

            ap_data[p_id]["grand_total"] += item_total

            item_batch_numbers = []
            item_batches = []
            seen_item_batch_nums = set()

            for b in item.generated_batches.all():
                if not b.is_active:
                    continue

                b_num = (b.batch_number or "").strip()
                if b_num and b_num not in seen_item_batch_nums:
                    seen_item_batch_nums.add(b_num)
                    item_batch_numbers.append(b_num)
                if b_num and b_num not in ap_data[p_id]["batch_numbers"]:
                    ap_data[p_id]["batch_numbers"].append(b_num)

                b_ret_amt = float(b.return_amount or 0)
                item_batches.append(
                    {
                        "id": b.id,
                        "batch_number": b.batch_number,
                        "return_type": b.return_type,
                        "return_qty": float(b.return_qty or 0),
                        "return_amount": b_ret_amt,
                        "original_qty": float(b.original_qty or 0),
                        "remaining_qty": float(b.remaining_qty or 0),
                    }
                )

                if b.id not in seen_batch_ids_by_provider[p_id]:
                    seen_batch_ids_by_provider[p_id].add(b.id)
                    ap_data[p_id]["return_amount"] += b_ret_amt

            ap_data[p_id]["items"].append(
                {
                    "item_id": item.id,
                    "requisition_id": item.requisition.id,
                    "request_date": item.requisition.request_date,
                    "material_id": item.material_id,
                    "material_name": item.material.name,
                    "quantity": qty,
                    "purchased_price": price,
                    "item_total": item_total,
                    "batch_numbers": item_batch_numbers,
                    "batches": item_batches,
                    "remark": item.remark or "",
                }
            )

        for row in ap_data.values():
            row["net_grand_total"] = max(row["grand_total"] - row["return_amount"], 0.0)

        return Response(list(ap_data.values()), status=status.HTTP_200_OK)

    @action(detail=False, methods=["post"], url_path="ap_movement")
    @transaction.atomic
    def ap_movement(self, request):
        """
        應付貨款退貨／折讓異動：
        - 手動指定批號 (batch_id)、異動類型 (RETURN / ALLOWANCE)、退回貨量 (return_qty)、金額 (return_amount)
        - 透過 select_for_update 鎖定批號，依「目標扣減量 - 歷史已扣減量 (batch.return_qty)」做差額調整，並持久化寫入 DB
        """
        user = request.user if request.user and request.user.is_authenticated else None
        if not user:
            raise NotAuthenticated("無法識別使用者身分，拒絕操作。")

        batch_id = request.data.get("batch_id")
        movement_type = (
            str(request.data.get("movement_type") or "RETURN").upper().strip()
        )
        disposal_type_raw = request.data.get("disposal_type")
        return_qty_raw = request.data.get("return_qty", 0)
        return_amount_raw = request.data.get("return_amount", 0)
        detail = (request.data.get("detail") or "").strip()

        if movement_type not in ["RETURN", "ALLOWANCE"]:
            return Response(
                {"error": "無效的異動類型，僅支援 RETURN（退貨）或 ALLOWANCE（折讓）"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        valid_disposals = {choice[0] for choice in BatchInventory.DISPOSAL_CHOICES}
        disposal_type = None
        if disposal_type_raw is not None and str(disposal_type_raw).strip() != "":
            disposal_type = str(disposal_type_raw).upper().strip()
            if disposal_type == "NONE_ACTION":
                disposal_type = "NONE"
            if disposal_type not in valid_disposals:
                return Response(
                    {"error": "無效的處置狀態"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if not batch_id:
            return Response(
                {"error": "必須選擇批號 (batch_id)"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            target_qty = Decimal(str(return_qty_raw if return_qty_raw != "" else 0))
            amt = Decimal(str(return_amount_raw if return_amount_raw != "" else 0))
        except (InvalidOperation, ValueError, TypeError):
            return Response(
                {"error": "數量或金額格式錯誤"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if target_qty < 0 or amt < 0:
            return Response(
                {"error": "數量與金額不得為負數"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            parsed_date = timezone.localtime(timezone.now()).date()
            batch = BatchInventory.objects.select_for_update().get(
                id=int(batch_id), is_active=True
            )
            usage = batch.get_active_usage(include_tuple=False)
            if usage["has_active_usage"]:
                return Response(
                    {
                        "error": f"批號 {batch.batch_number} 目前仍有使用中的單據，禁止執行退貨、折讓或任何批號處置",
                        "affected_mrps": usage["affected_mrps"],
                        "affected_production_orders": usage[
                            "affected_production_orders"
                        ],
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )

            prev_return_type = batch.return_type
            has_prior_movement = bool(prev_return_type) or (
                bool(batch.disposal_type) and batch.disposal_type != "NONE"
            )

            already_deducted = batch.return_qty or Decimal("0.0000")
            effective_target_qty = (
                already_deducted
                if (has_prior_movement and target_qty == 0 and already_deducted > 0)
                else target_qty
            )

            qty_delta = effective_target_qty - already_deducted
            update_fields = ["return_type", "return_qty", "return_amount"]

            if qty_delta > 0:
                if batch.remaining_qty < qty_delta:
                    return Response(
                        {
                            "error": f"批號 {batch.batch_number} 剩餘庫存不足（剩餘 {batch.remaining_qty}，欲扣 {qty_delta}）"
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                batch.remaining_qty -= qty_delta
                update_fields.append("remaining_qty")
            elif qty_delta < 0:
                batch.remaining_qty = min(
                    batch.original_qty, batch.remaining_qty + abs(qty_delta)
                )
                update_fields.append("remaining_qty")

            batch.return_type = movement_type
            batch.return_qty = effective_target_qty
            batch.return_amount = amt

            if disposal_type:
                batch.disposal_type = disposal_type
                update_fields.append("disposal_type")

            batch.save(update_fields=update_fields)

            type_label = "退貨" if movement_type == "RETURN" else "折讓"
            full_username = (
                f"{user.last_name}{user.first_name}".strip() or user.username
            )
            log_detail = (
                f"{full_username} 對批號 {batch.batch_number} 執行應付{type_label}"
                f"（日期: {parsed_date}，累計扣減貨量: {effective_target_qty}，本次庫存變動: {qty_delta}，金額: ${amt}，原因: {detail or '無'}）"
            )
            BatchInventoryLog.objects.create(
                batch_inventory=batch,
                user=user,
                action_detail=log_detail,
            )

            return Response(
                {
                    "message": f"已完成應付{type_label}並更新批號 {batch.batch_number} 庫存",
                    "batch_id": batch.id,
                    "batch_number": batch.batch_number,
                    "remaining_qty": float(batch.remaining_qty),
                    "return_type": batch.return_type,
                    "disposal_type": batch.disposal_type,
                    "movement_type": movement_type,
                    "return_qty": float(batch.return_qty),
                    "return_amount": float(batch.return_amount),
                    "movement_date": parsed_date.strftime("%Y-%m-%d"),
                    "detail": detail,
                },
                status=status.HTTP_200_OK,
            )

        except (ValueError, TypeError, BatchInventory.DoesNotExist):
            return Response(
                {"error": "找不到啟用中的批號庫存"},
                status=status.HTTP_404_NOT_FOUND,
            )


class MiscTransactionRecordViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    """管理公司雜支、零用金提領紀錄"""

    queryset = MiscTransactionRecord.objects.filter(is_active=True).order_by(
        "-transaction_date", "-id"
    )
    serializer_class = MiscTransactionRecordSerializer

    # 支援「名稱(生鮮)」、「備註」的模糊搜尋，以及類別過濾
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    search_fields = ["category", "note"]
    filterset_fields = ["transaction_type", "sub_category"]

    def get_permissions(self):
        return [IsAuthenticated()]

    def list(self, request, *args, **kwargs):
        queryset = self.filter_queryset(self.get_queryset())

        # 搜尋時間區間
        start_date = request.query_params.get("start_date")
        end_date = request.query_params.get("end_date")

        if start_date:
            queryset = queryset.filter(transaction_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(transaction_date__lte=end_date)

        page = self.paginate_queryset(queryset)
        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)


class PaymentRecordViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    """管理客戶收款與廠商付款、支票紀錄及自動沖銷"""

    serializer_class = PaymentRecordSerializer
    filter_backends = [filters.DjangoFilterBackend]
    filterset_fields = ["partner_type", "payment_method", "customer", "provider"]

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        return (
            PaymentRecord.objects.filter(is_active=True)
            .select_related("customer", "provider", "created_by")
            .prefetch_related(
                "method_details",
                "checks",
                "write_offs__delivery_note",
                "write_offs__purchase_requisition",
            )
            .order_by("-payment_date", "-id")
        )

    @action(detail=False, methods=["get"])
    def pending_checks(self, request):
        """取得含有尚未兌現支票的金流紀錄列表"""
        records = (
            self.get_queryset()
            .filter(checks__is_active=True, checks__is_cleared=False)
            .distinct()
        )
        serializer = self.get_serializer(records, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def clear_check(self, request, pk=None):
        """將該筆金流底下的支票標記為已兌現 (亦支援傳入 check_id 單張兌現)"""
        record = self.get_object()
        check_id = request.data.get("check_id")
        clear_date = request.data.get("cleared_date")

        if not clear_date:
            return Response(
                {"error": "兌現日期有誤"}, status=status.HTTP_400_BAD_REQUEST
            )

        checks_qs = record.checks.filter(is_active=True, is_cleared=False)
        if check_id:
            checks_qs = checks_qs.filter(id=check_id)

        if not checks_qs.exists():
            return Response(
                {"error": "找不到待兌現的支票紀錄"}, status=status.HTTP_400_BAD_REQUEST
            )

        cleared_numbers = list(checks_qs.values_list("check_number", flat=True))
        checks_qs.update(is_cleared=True, cleared_date=clear_date)

        user = self.get_valid_user()
        self._record_db_log(
            record,
            user,
            f"{user.last_name}{user.first_name} 將支票 ({', '.join(cleared_numbers)}) 標記為已兌現",
        )

        return Response({"message": "支票已成功兌現"}, status=status.HTTP_200_OK)

    @transaction.atomic
    def perform_destroy(self, instance):
        """作廢金流紀錄，並自動回滾關聯銷貨單/進貨單的已付金額"""
        user = self.get_valid_user()
        full_username = f"{user.last_name}{user.first_name}"

        for wo in instance.write_offs.select_related(
            "delivery_note", "purchase_requisition"
        ).all():
            if wo.delivery_note:
                dn = DeliveryNote.objects.select_for_update().get(
                    id=wo.delivery_note.id
                )
                dn.paid_amount = max(
                    (dn.paid_amount or Decimal("0.00")) - wo.allocated_amount,
                    Decimal("0.00"),
                )
                dn.save(update_fields=["paid_amount"])
            elif wo.purchase_requisition:
                pr = PurchaseRequisition.objects.select_for_update().get(
                    id=wo.purchase_requisition.id
                )
                pr.paid_amount = max(
                    (pr.paid_amount or Decimal("0.00")) - wo.allocated_amount,
                    Decimal("0.00"),
                )
                pr.save(update_fields=["paid_amount"])

        instance.checks.filter(is_active=True).update(is_active=False)
        instance.is_active = False
        instance.save(update_fields=["is_active"])

        self._record_db_log(
            instance,
            user,
            f"{full_username} 作廢了金流紀錄 #{instance.id} (金額 ${instance.amount}) 並回滾單據沖銷金額",
        )


class ProductPackageOrderRelationViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = ProductPackageOrderRelation.objects.filter(is_active=True).order_by(
        "-id"
    )
    serializer_class = ProductPackageOrderRelationSerializer

    def get_permissions(self):
        return [IsAuthenticated()]


class PackageOrderViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    queryset = (
        PackageOrder.objects.filter(is_active=True)
        .prefetch_related(
            "product_relations__product", "product_relations__semi_material"
        )
        .order_by("-id")
    )
    serializer_class = PackageOrderSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]

    search_fields = [
        "order_number",
        "product_relations__product__name",
        "product_relations__semi_material__name",
        "product_relations__semi_material__code",
    ]

    def get_permissions(self):
        return [IsAuthenticated()]


class PurchaseInvoiceViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    """
    進貨發票管理：
    處理發票的新增、查詢，以及發票與進貨單 (PurchaseRequisition) 的多對多綁定。
    """

    serializer_class = PurchaseInvoiceSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    search_fields = ["invoice_number", "buyer_title", "buyer_tax_id"]

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        # 解決 N+1 問題：預載供應商與關聯的發票明細、進貨單
        queryset = (
            PurchaseInvoice.objects.filter(is_active=True)
            .select_related("provider")
            .prefetch_related("items", "requisitions")
            .order_by("-invoice_date", "-id")
        )

        # 支援發票日期區間搜尋
        start_date = self.request.query_params.get("start_date")
        end_date = self.request.query_params.get("end_date")

        if start_date:
            queryset = queryset.filter(invoice_date__gte=start_date)
        if end_date:
            queryset = queryset.filter(invoice_date__lte=end_date)

        return queryset


class MaterialShortageListViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    serializer_class = MaterialShortageListSerializer
    filter_backends = [filters.DjangoFilterBackend, SearchFilter]
    filterset_fields = ["status", "shortage_date", "source_mrp", "customer_order"]
    search_fields = ["remark", "items__material__name", "items__material__code"]

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        active_items_prefetch = Prefetch(
            "items",
            queryset=MaterialShortageItem.objects.filter(is_active=True)
            .select_related("material", "purchase_requisition")
            .order_by("id"),
        )
        return (
            MaterialShortageList.objects.filter(is_active=True)
            .select_related("source_mrp", "customer_order", "created_by")
            .prefetch_related(active_items_prefetch)
            .order_by("-shortage_date", "-id")
        )

    @transaction.atomic
    def perform_destroy(self, instance):
        user = self.get_valid_user()
        full_username = f"{user.last_name}{user.first_name}"

        try:
            instance.items.filter(is_active=True).update(is_active=False)
            instance.is_active = False
            instance.save(update_fields=["is_active"])

            action_detail = (
                f"{full_username} 刪除了物料缺料清單 #{instance.id} "
                f"(日期: {instance.shortage_date}) 並停用其所有缺料明細"
            )
            self._record_db_log(instance, user, action_detail)
        except Exception as exc:
            raise ValidationError(f"刪除物料缺料清單失敗：{exc!s}")

    @action(detail=True, methods=["post"], url_path="create_purchase_requisition")
    @transaction.atomic
    def create_purchase_requisition(self, request, pk=None):
        """
        依據前端逐筆填寫的請購明細資料，建立 PurchaseRequisition 與 PurchaseRequisitionItem，
        並同步更新對應缺料明細的請購狀態與缺料清單狀態。
        """
        user = self.get_valid_user()
        full_username = f"{user.last_name}{user.first_name}"
        shortage_list = self.get_object()

        raw_items = request.data.get("items")
        if not isinstance(raw_items, list) or len(raw_items) == 0:
            return Response(
                {"error": "請至少提供一筆請購明細資料"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        applicant = (
            request.data.get("applicant") or full_username.strip() or user.username
        )
        request_date = request.data.get("request_date") or timezone.localtime(
            timezone.now()
        ).strftime("%Y-%m-%d")

        shortage_items_qs = shortage_list.items.filter(is_active=True).select_related(
            "material"
        )
        by_item_id = {it.id: it for it in shortage_items_qs}
        by_material_id = {}
        for it in shortage_items_qs:
            if it.material_id not in by_material_id and not it.is_purchased:
                by_material_id[it.material_id] = it
        for it in shortage_items_qs:
            if it.material_id not in by_material_id:
                by_material_id[it.material_id] = it

        requested_mat_ids = []
        for row in raw_items:
            if not isinstance(row, dict):
                return Response(
                    {"error": "請購明細格式錯誤"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            s_item_id = row.get("shortage_item_id")
            matched_s_item = (
                by_item_id.get(int(s_item_id)) if s_item_id is not None else None
            )
            mat_id = (
                row.get("material_id")
                or row.get("material")
                or (matched_s_item.material_id if matched_s_item else None)
            )
            if mat_id is not None:
                requested_mat_ids.append(int(mat_id))

        materials_map = {
            m.id: m
            for m in Material.objects.filter(
                id__in=set(requested_mat_ids), is_active=True
            ).only("id", "name", "unit")
        }

        normalized_items = []
        matched_shortage_items = []

        for row in raw_items:
            s_item_id = row.get("shortage_item_id")
            matched_s_item = None
            if s_item_id is not None:
                try:
                    matched_s_item = by_item_id.get(int(s_item_id))
                except (ValueError, TypeError):
                    return Response(
                        {"error": f"無效的 shortage_item_id: {s_item_id}"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if not matched_s_item:
                    return Response(
                        {"error": f"找不到所屬缺料明細 #{s_item_id}"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            raw_mat_id = (
                row.get("material_id")
                or row.get("material")
                or (matched_s_item.material_id if matched_s_item else None)
            )
            if raw_mat_id is None:
                return Response(
                    {"error": "請購明細缺少物料 ID"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                mat_id_int = int(raw_mat_id)
            except (ValueError, TypeError):
                return Response(
                    {"error": f"無效的物料 ID: {raw_mat_id}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            mat_obj = materials_map.get(mat_id_int)
            if not mat_obj:
                return Response(
                    {"error": f"找不到啟用中的物料 ID: {mat_id_int}"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            if not matched_s_item:
                matched_s_item = by_material_id.get(mat_id_int)

            qty_val = row.get(
                "quantity",
                matched_s_item.shortage_qty if matched_s_item else None,
            )
            price_val = row.get("purchased_price")

            if qty_val is None or qty_val == "":
                return Response(
                    {"error": f"物料 {mat_obj.name} 缺少請購數量"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if price_val is None or price_val == "":
                return Response(
                    {"error": f"物料 {mat_obj.name} 缺少採購單價"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            try:
                if Decimal(str(qty_val)) <= 0:
                    return Response(
                        {"error": f"物料 {mat_obj.name} 的請購數量必須大於 0"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                if Decimal(str(price_val)) < 0:
                    return Response(
                        {"error": f"物料 {mat_obj.name} 的採購單價不得為負數"},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
            except (InvalidOperation, ValueError, TypeError):
                return Response(
                    {"error": f"物料 {mat_obj.name} 的數量或單價格式錯誤"},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            provider_id = row.get("material_provider_id")
            if provider_id is None:
                provider_id = row.get("material_provider")

            normalized_item = {
                "material_id": mat_id_int,
                "quantity": qty_val,
                "unit": row.get("unit")
                or (matched_s_item.unit if matched_s_item else None)
                or mat_obj.unit
                or "Kg",
                "purchased_price": price_val,
                "material_provider_id": provider_id,
                "expected_delivery_date": row.get("expected_delivery_date"),
                "remark": row.get("remark")
                if row.get("remark") is not None
                else f"缺料清單 #{shortage_list.id} ({shortage_list.shortage_date})",
                "in_stock_spec": row.get("in_stock_spec"),
                "package_qty": row.get("package_qty"),
                "aux_unit": row.get("aux_unit"),
                "aux_quantity": row.get("aux_quantity"),
            }
            if row.get("is_done") is not None:
                normalized_item["is_done"] = bool(row.get("is_done"))

            normalized_items.append(normalized_item)
            if matched_s_item:
                matched_shortage_items.append(matched_s_item)

        pr_payload = {
            "request_date": request_date,
            "applicant": applicant,
            "status": request.data.get("status") or "waiting",
            "items": normalized_items,
        }
        if request.data.get("invoices_payload") is not None:
            pr_payload["invoices_payload"] = request.data.get("invoices_payload")

        try:
            pr_serializer = PurchaseRequisitionSerializer(
                data=pr_payload, context={"request": request}
            )
            pr_serializer.is_valid(raise_exception=True)

            items_data = pr_serializer.validated_data.pop("items", [])
            invoices_payload = pr_serializer.validated_data.pop("invoices_payload", [])

            pr_instance = pr_serializer.save(created_by=user)

            created_items = []
            for item_data in items_data:
                created_items.append(
                    PurchaseRequisitionItem.objects.create(
                        requisition=pr_instance, **item_data
                    )
                )

            item_by_id = {it.id: it for it in created_items}
            item_by_name = {
                it.material_name: it for it in created_items if it.material_name
            }
            done_item_ids = set()

            for inv_data in invoices_payload:
                inv_items = inv_data.pop("items", [])
                inv_data.pop("requisitions", None)
                invoice = PurchaseInvoice.objects.create(created_by=user, **inv_data)
                invoice.requisitions.set([pr_instance])

                for inv_item in inv_items:
                    pr_item_obj = inv_item.get("pr_item")
                    if not pr_item_obj and inv_item.get("item_name"):
                        pr_item_obj = item_by_name.get(inv_item.get("item_name"))
                    if pr_item_obj and pr_item_obj.id in item_by_id:
                        inv_item["pr_item"] = item_by_id[pr_item_obj.id]
                        done_item_ids.add(pr_item_obj.id)
                    PurchaseInvoiceItem.objects.create(invoice=invoice, **inv_item)

                PurchaseInvoiceLog.objects.create(
                    invoice=invoice,
                    user=user,
                    action_detail=(
                        f"{full_username} 建立了進貨發票 {invoice.invoice_number} "
                        f"(透過請購單 #{pr_instance.id} / 缺料清單 #{shortage_list.id})"
                    ),
                )

            if done_item_ids:
                PurchaseRequisitionItem.objects.filter(
                    id__in=done_item_ids, requisition=pr_instance
                ).update(is_done=True)

            target_s_ids = list({it.id for it in matched_shortage_items})
            if target_s_ids:
                MaterialShortageItem.objects.filter(
                    id__in=target_s_ids,
                    shortage_list=shortage_list,
                    is_active=True,
                ).update(is_purchased=True, purchase_requisition=pr_instance)

            has_unpurchased = shortage_list.items.filter(
                is_active=True, is_purchased=False
            ).exists()
            if not has_unpurchased and shortage_list.status != "COMPLETED":
                shortage_list.status = "COMPLETED"
                shortage_list.save(update_fields=["status"])

            self._record_db_log(
                pr_instance,
                user,
                f"{full_username} 建立了請購單 #{pr_instance.id} (來源缺料清單 #{shortage_list.id})",
            )
            self._record_db_log(
                shortage_list,
                user,
                (
                    f"{full_username} 由缺料清單 #{shortage_list.id} 建立請購單 "
                    f"PR #{pr_instance.id} (共 {len(created_items)} 筆明細)"
                ),
            )

            refreshed_pr = (
                PurchaseRequisition.objects.filter(pk=pr_instance.pk)
                .prefetch_related(
                    Prefetch(
                        "items",
                        queryset=PurchaseRequisitionItem.objects.filter(
                            is_active=True
                        ).prefetch_related("generated_batches"),
                    ),
                    "invoices",
                )
                .first()
            )
            return Response(
                {
                    "message": "已成功產生物料請購單",
                    "purchase_requisition": PurchaseRequisitionSerializer(
                        refreshed_pr or pr_instance
                    ).data,
                },
                status=status.HTTP_201_CREATED,
            )

        except Exception as exc:
            return Response(
                {"error": f"建立物料請購單失敗：{exc!s}"},
                status=status.HTTP_400_BAD_REQUEST,
            )


class ProductionOrderMergeGroupViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    """生產單合併群組 ViewSet（查詢、新增/移除成員、解散群組與稽核 Log）"""

    serializer_class = ProductionOrderMergeGroupSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_queryset(self):
        active_members_prefetch = Prefetch(
            "members",
            queryset=ProductionOrderMergeMember.objects.filter(
                is_active=True
            ).select_related("production_order", "production_order__product"),
        )
        return (
            ProductionOrderMergeGroup.objects.filter(is_active=True)
            .prefetch_related(active_members_prefetch)
            .order_by("-id")
        )

    @transaction.atomic
    def perform_create(self, serializer):
        user = self.get_valid_user()
        group = serializer.save()

        orders = [
            m.production_order
            for m in group.members.filter(is_active=True).select_related(
                "production_order"
            )
            if m.production_order
        ]
        self.record_merge_audit(user, group, orders, "MERGE")

    @action(detail=True, methods=["post"], url_path="add_members")
    @transaction.atomic
    def add_members(self, request, pk=None):
        """將同 PRODUCT 的生產單加入既有合併群組"""
        user = self.get_valid_user()
        group = ProductionOrderMergeGroup.objects.select_for_update().get(
            pk=self.get_object().pk, is_active=True
        )

        raw_ids = request.data.get("production_order_ids") or []
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValidationError("請提供要加入的 production_order_ids。")

        try:
            order_ids = [int(x) for x in raw_ids]
        except (ValueError, TypeError):
            raise ValidationError("production_order_ids 格式錯誤。")

        orders = list(
            ProductionOrder.objects.select_for_update()
            .select_related("product")
            .filter(id__in=order_ids, is_active=True)
        )
        if len(orders) != len(set(order_ids)):
            raise ValidationError("部分生產單不存在或已停用。")

        existing_members = list(
            group.members.filter(is_active=True).select_related("production_order")
        )
        existing_product_ids = {
            m.production_order.product_id
            for m in existing_members
            if m.production_order
        }
        incoming_product_ids = {o.product_id for o in orders}

        if len(incoming_product_ids) > 1 or (
            existing_product_ids and incoming_product_ids != existing_product_ids
        ):
            raise ValidationError("只能加入相同產品的生產單。")

        for o in orders:
            if not o.product or o.product.type != "PRODUCT":
                raise ValidationError(
                    f"生產單 {o.order_number} 的產品類型不是 PRODUCT，無法併單。"
                )

        existing_map = {
            m.production_order_id: m
            for m in ProductionOrderMergeMember.objects.filter(
                group=group, production_order_id__in=order_ids
            )
        }
        added_orders = []
        for order in orders:
            member = existing_map.get(order.id)
            if member:
                if not member.is_active:
                    member.is_active = True
                    member.save(update_fields=["is_active"])
                    added_orders.append(order)
            else:
                ProductionOrderMergeMember.objects.create(
                    group=group, production_order=order, is_active=True
                )
                added_orders.append(order)

        if added_orders:
            self.record_merge_audit(user, group, added_orders, "ADD_MEMBER")

        refreshed = self.get_queryset().filter(pk=group.pk).first() or group
        return Response(
            ProductionOrderMergeGroupSerializer(refreshed).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["post"], url_path="remove_member")
    @transaction.atomic
    def remove_member(self, request, pk=None):
        """從合併群組移除單一生產單；若剩餘有效成員 < 2 則自動解散群組"""
        user = self.get_valid_user()
        group = ProductionOrderMergeGroup.objects.select_for_update().get(
            pk=self.get_object().pk, is_active=True
        )

        raw_po_id = request.data.get("production_order_id")
        if raw_po_id in [None, ""]:
            raise ValidationError("缺少 production_order_id。")

        try:
            po_id = int(raw_po_id)
        except (ValueError, TypeError):
            raise ValidationError("無效的 production_order_id。")

        member = (
            ProductionOrderMergeMember.objects.select_for_update()
            .select_related("production_order")
            .filter(group=group, production_order_id=po_id, is_active=True)
            .first()
        )
        if not member:
            raise ValidationError("該生產單不在目前的合併群組中。")

        removed_order = member.production_order
        member.is_active = False
        member.save(update_fields=["is_active"])

        remaining_members = list(
            group.members.filter(is_active=True).select_related("production_order")
        )
        remaining_orders = [
            m.production_order for m in remaining_members if m.production_order
        ]

        if len(remaining_orders) < 2:
            for m in remaining_members:
                m.is_active = False
                m.save(update_fields=["is_active"])
            group.is_active = False
            group.save(update_fields=["is_active"])

            audit_targets = [removed_order] + remaining_orders
            self.record_merge_audit(
                user,
                group,
                [o for o in audit_targets if o],
                "DISSOLVE",
                extra_note=f"移除 {removed_order.order_number if removed_order else po_id} 後剩餘不足 2 單",
            )
            return Response(
                {"message": "已移除成員，剩餘不足 2 單故群組已解散", "dissolved": True},
                status=status.HTTP_200_OK,
            )

        if removed_order:
            self.record_merge_audit(user, group, [removed_order], "REMOVE_MEMBER")

        refreshed = self.get_queryset().filter(pk=group.pk).first() or group
        return Response(
            ProductionOrderMergeGroupSerializer(refreshed).data,
            status=status.HTTP_200_OK,
        )

    @transaction.atomic
    def perform_destroy(self, instance):
        """解散合併群組（停用所有成員關聯與群組主檔，並寫入 Log）"""
        user = self.get_valid_user()
        group = ProductionOrderMergeGroup.objects.select_for_update().get(
            pk=instance.pk
        )

        active_members = list(
            group.members.select_for_update()
            .filter(is_active=True)
            .select_related("production_order")
        )
        orders = [m.production_order for m in active_members if m.production_order]

        for m in active_members:
            m.is_active = False
            m.save(update_fields=["is_active"])

        group.is_active = False
        group.save(update_fields=["is_active"])

        self.record_merge_audit(user, group, orders, "DISSOLVE")


class CompanyBankAccountViewSet(CRUDAuditMixin, viewsets.ModelViewSet):
    """公司銀行帳戶 CRUD ViewSet"""

    queryset = CompanyBankAccount.objects.filter(is_active=True).order_by(
        "-is_default", "-id"
    )
    serializer_class = CompanyBankAccountSerializer

    def get_permissions(self):
        return [IsAuthenticated()]

    def get_serializer_class(self):
        if self.action in {"create", "update", "partial_update"}:
            return CompanyBankAccountWriteSerializer
        return CompanyBankAccountSerializer

    def get_queryset(self):
        include_inactive = str(
            self.request.query_params.get("include_inactive") or ""
        ).lower() in {"true", "1", "yes"}
        base_qs = (
            CompanyBankAccount.objects.all()
            if include_inactive
            else CompanyBankAccount.objects.filter(is_active=True)
        )
        return base_qs.select_related("created_by").order_by("-is_default", "-id")

    @transaction.atomic
    def perform_create(self, serializer):
        user = self.get_valid_user()
        full_username = self._format_user_name(user)

        if serializer.validated_data.get("is_default"):
            CompanyBankAccount.objects.select_for_update().filter(
                is_active=True, is_default=True
            ).update(is_default=False)

        instance = serializer.save(created_by=user)
        self._record_db_log(
            instance,
            user,
            (
                f"{full_username} 建立了公司銀行帳戶 "
                f"{instance.bank_name} ({instance.bank_code}-{instance.branch_code}) "
                f"{instance.account_number}"
            ),
        )

    @transaction.atomic
    def perform_update(self, serializer):
        old_instance = CompanyBankAccount.objects.select_for_update().get(
            pk=serializer.instance.pk
        )
        serializer.instance = old_instance

        if serializer.validated_data.get("is_default"):
            CompanyBankAccount.objects.select_for_update().filter(
                is_active=True, is_default=True
            ).exclude(pk=old_instance.pk).update(is_default=False)

        super().perform_update(serializer)

    @transaction.atomic
    def perform_destroy(self, instance):
        user = self.get_valid_user()
        full_username = self._format_user_name(user)

        target = CompanyBankAccount.objects.select_for_update().get(pk=instance.pk)
        update_fields = ["is_active"]
        target.is_active = False
        if target.is_default:
            target.is_default = False
            update_fields.append("is_default")
        target.save(update_fields=update_fields)

        self._record_db_log(
            target,
            user,
            (
                f"{full_username} 停用了公司銀行帳戶 "
                f"{target.bank_name} ({target.bank_code}-{target.branch_code}) "
                f"{target.account_number}"
            ),
        )
