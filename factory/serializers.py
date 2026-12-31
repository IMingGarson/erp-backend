from decimal import Decimal

from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer

from .models import (
    BOM,
    BatchInventory,
    BatchInventoryLog,
    BatchQCRecord,
    CustomerOrder,
    CustomerQuotation,
    CustomerQuotationItem,
    DeliveryNote,
    Ingredient,
    Material,
    MaterialIngredient,
    MaterialProvider,
    MaterialProviderPrice,
    MaterialProviderQuotation,
    MaterialRequirementPlan,
    MaterialShortageItem,
    MaterialShortageList,
    MiscTransactionRecord,
    NutritionSnapshot,
    PackageOrder,
    PaymentCheck,
    PaymentMethodDetail,
    PaymentRecord,
    PaymentWriteOff,
    ProductionLog,
    ProductionOrder,
    ProductionOrderMergeGroup,
    ProductionOrderMergeMember,
    ProductPackageOrderRelation,
    ProductProfile,
    PurchaseInvoice,
    PurchaseInvoiceItem,
    PurchaseRequisition,
    PurchaseRequisitionItem,
    UserProfile,
    Vendor,
)


class UserProfileSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = UserProfile
        fields = ["id", "username", "department", "is_active"]
        read_only_fields = ["id"]

    def to_representation(self, instance):
        return {
            "id": instance.id,
            "username": instance.user.username,
            "first_name": instance.user.first_name,
            "last_name": instance.user.last_name,
            "department": instance.department,
            "onboarding_date": instance.onboarding_date.strftime("%Y-%m-%d"),
            "is_active": instance.is_active,
        }


class UserCreateSerializer(serializers.ModelSerializer):
    username = serializers.CharField(write_only=True)
    password = serializers.CharField(write_only=True, style={"input_type": "password"})
    first_name = serializers.CharField(write_only=True)
    last_name = serializers.CharField(write_only=True)
    onboarding_date = serializers.DateField(write_only=True)

    class Meta:
        model = UserProfile
        fields = [
            "username",
            "password",
            "department",
            "first_name",
            "last_name",
            "onboarding_date",
        ]

    @transaction.atomic
    def create(self, validated_data):
        username = validated_data.pop("username")
        password = validated_data.pop("password")
        department = validated_data.pop("department")
        first_name = validated_data.pop("first_name")
        last_name = validated_data.pop("last_name")
        onboarding_date = validated_data.pop("onboarding_date")

        user = User.objects.create_user(
            username=username,
            password=password,
            first_name=first_name,
            last_name=last_name,
        )

        profile = UserProfile.objects.create(
            user=user, department=department, onboarding_date=onboarding_date
        )
        return profile

    def to_representation(self, instance):
        return {
            "id": instance.id,
            "username": instance.user.username,
            "first_name": instance.user.first_name,
            "last_name": instance.user.last_name,
            "department": instance.department,
            "onboarding_date": instance.onboarding_date,
            "is_active": instance.is_active,
        }


class UserUpdateSerializer(serializers.ModelSerializer):
    first_name = serializers.CharField(required=False)
    last_name = serializers.CharField(required=False)
    password = serializers.CharField(required=False, write_only=True)
    username = serializers.CharField(read_only=True, source="user.username")

    class Meta:
        model = UserProfile
        fields = [
            "username",
            "first_name",
            "last_name",
            "password",
            "department",
            "onboarding_date",
            "is_active",
        ]

    @transaction.atomic
    def update(self, instance, validated_data):
        user = instance.user

        password = validated_data.pop("password", None)
        if password:
            user.set_password(password)

        user_fields = [
            "first_name",
            "last_name",
            "department",
            "onboarding_date",
        ]
        for field in user_fields:
            if field in validated_data:
                setattr(user, field, validated_data.pop(field))
        user.save()

        return super().update(instance, validated_data)

    def to_representation(self, instance):
        return {
            "id": instance.id,
            "username": instance.user.username,
            "first_name": instance.user.first_name,
            "last_name": instance.user.last_name,
            "department": instance.department,
            "onboarding_date": instance.onboarding_date.strftime("%Y-%m-%d"),
            "is_active": instance.is_active,
        }


class ProductProfileSerializer(serializers.ModelSerializer):
    outer_pack = serializers.SerializerMethodField()
    inner_pack = serializers.SerializerMethodField()
    outer_pack_id = serializers.SerializerMethodField()
    inner_pack_id = serializers.SerializerMethodField()
    outer_pack_capacity = serializers.SerializerMethodField()
    inner_pack_capacity = serializers.SerializerMethodField()
    spec = serializers.SerializerMethodField()
    sales_unit = serializers.SerializerMethodField()
    sales_pack_unit = serializers.SerializerMethodField()
    sales_unit_quantity = serializers.SerializerMethodField()
    sales_pack_quantity = serializers.SerializerMethodField()

    class Meta:
        model = ProductProfile
        fields = [
            "id",
            "material",
            "vendor",
            "outer_pack",
            "inner_pack",
            "outer_pack_id",
            "inner_pack_id",
            "outer_pack_capacity",
            "inner_pack_capacity",
            "spec",
            "sales_unit",
            "sales_pack_unit",
            "sales_unit_quantity",
            "sales_pack_quantity",
            "sales_price",
        ]

    def _get_po(self, obj):
        if hasattr(obj, "_cached_po"):
            return obj._cached_po

        relation = (
            obj.material.package_relations.filter(is_active=True).first()
            if obj.material
            else None
        )
        po = relation.package_order if relation else None

        obj._cached_po = po
        return po

    def _get_pack(self, obj, layer):
        po = self._get_po(obj)
        if po and isinstance(po.packaging_info, list):
            for p in po.packaging_info:
                if p.get("layer") == layer:
                    return p.get("material_id")
        return None

    def get_outer_pack(self, obj):
        return self._get_pack(obj, "outer")

    def get_inner_pack(self, obj):
        return self._get_pack(obj, "inner")

    def get_outer_pack_id(self, obj):
        return self._get_pack(obj, "outer")

    def get_inner_pack_id(self, obj):
        return self._get_pack(obj, "inner")

    def get_outer_pack_capacity(self, obj):
        pack_id = self._get_pack(obj, "outer")
        if pack_id:
            mat = Material.objects.filter(id=pack_id).first()
            return float(mat.pack_capacity) if mat and mat.pack_capacity else None
        return None

    def get_inner_pack_capacity(self, obj):
        pack_id = self._get_pack(obj, "inner")
        if pack_id:
            mat = Material.objects.filter(id=pack_id).first()
            return float(mat.pack_capacity) if mat and mat.pack_capacity else None
        return None

    def get_spec(self, obj):
        return self._get_po(obj).spec if self._get_po(obj) else None

    def get_sales_unit(self, obj):
        return self._get_po(obj).sales_unit if self._get_po(obj) else "箱"

    def get_sales_pack_unit(self, obj):
        return self._get_po(obj).sales_pack_unit if self._get_po(obj) else "-"

    def get_sales_unit_quantity(self, obj):
        return (
            float(self._get_po(obj).sales_unit_quantity) if self._get_po(obj) else 1.0
        )

    def get_sales_pack_quantity(self, obj):
        return (
            float(self._get_po(obj).sales_pack_quantity) if self._get_po(obj) else 0.0
        )


class MaterialProviderSerializer(serializers.ModelSerializer):
    creator_name = serializers.SerializerMethodField()

    class Meta:
        model = MaterialProvider
        fields = [
            "id",
            "name",  # 供應商名稱
            "code",  # 供應商代號
            "fax",  # 傳真號碼
            "tax_id",  # 統一編號
            "address",  # 公司地址
            "invoice_address",  # 發票地址
            "delivery_address",  # 送貨地址
            "phone",  # 聯絡電話
            "contact_person",  # 負責人名稱
            "contact_email",  # 聯絡 Email
            "bank_name",  # 銀行名稱
            "bank_account",  # 銀行帳號
            "note",  # 備註
            "is_active",  # 是否啟用
            "created_by",  # 建立者 (User ID)
            "creator_name",  # 建立者姓名
            "created_at",  # 建立時間
            "updated_at",  # 更新時間
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"


class IngredientSerializer(serializers.ModelSerializer):
    source_material_id = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.all(),
        source="source_material",
        required=False,
        allow_null=True,
        write_only=True,
    )

    class Meta:
        model = Ingredient
        fields = "__all__"
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def _resolve_raw_material_defaults(self, validated_data):
        raw_mat = validated_data.get("source_material")
        if raw_mat and raw_mat.type == "RAW":
            if not validated_data.get("name"):
                validated_data["name"] = raw_mat.name
            if not validated_data.get("nutrition_fact") and raw_mat.nutrition_fact:
                validated_data["nutrition_fact"] = raw_mat.nutrition_fact
            if not validated_data.get("allergen_info") and raw_mat.allergen_info:
                validated_data["allergen_info"] = raw_mat.allergen_info
            if "is_additive" not in validated_data and hasattr(raw_mat, "is_additive"):
                validated_data["is_additive"] = raw_mat.is_additive
        return validated_data

    def create(self, validated_data):
        validated_data = self._resolve_raw_material_defaults(validated_data)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        validated_data = self._resolve_raw_material_defaults(validated_data)
        return super().update(instance, validated_data)


class MaterialIngredientListSerializer(serializers.ListSerializer):
    def to_representation(self, data):
        iterable = data.all() if hasattr(data, "all") else data
        active_data = [item for item in iterable if item.is_active]
        return super().to_representation(active_data)


class RawMaterialAsIngredientField(serializers.Field):
    def to_internal_value(self, data):
        if data is None or data == "":
            raise serializers.ValidationError("缺少成分對應的原物料 ID。")

        raw_mat = Material.objects.filter(id=data, type="RAW", is_active=True).first()
        if raw_mat:
            existing_ing = Ingredient.objects.filter(
                source_material=raw_mat, is_active=True
            ).first()
            if existing_ing:
                return existing_ing

            request = self.context.get("request") if hasattr(self, "context") else None
            user = (
                request.user
                if request
                and getattr(request, "user", None)
                and request.user.is_authenticated
                else raw_mat.created_by
            )
            return Ingredient.objects.create(
                name=raw_mat.name,
                source_type="MANUAL",
                nutrition_fact=raw_mat.nutrition_fact or {},
                allergen_info=raw_mat.allergen_info or "",
                is_additive=getattr(raw_mat, "is_additive", False),
                legal_limit_percent=getattr(raw_mat, "legal_limit_percent", None),
                additive_license_no=getattr(raw_mat, "additive_license_no", "") or "",
                license_valid_date=getattr(raw_mat, "license_valid_date", None),
                source_material=raw_mat,
                created_by=user,
            )

        ing = Ingredient.objects.filter(id=data, is_active=True).first()
        if ing:
            return ing

        raise serializers.ValidationError(
            f'無效的主鍵 "{data}" - 找不到對應的原物料或成分物件。'
        )

    def to_representation(self, value):
        return value.source_material_id or value.id


class MaterialIngredientSerializer(serializers.ModelSerializer):
    ingredient_detail = IngredientSerializer(source="ingredient", read_only=True)
    ingredient_id = RawMaterialAsIngredientField(source="ingredient")

    class Meta:
        model = MaterialIngredient
        fields = ["id", "is_active", "ingredient_id", "ingredient_detail"]
        list_serializer_class = MaterialIngredientListSerializer


class BOMItemSerializer(serializers.ModelSerializer):
    child_code = serializers.CharField(source="child.code", read_only=True)
    child_name = serializers.CharField(source="child.name", read_only=True)
    child_type = serializers.CharField(source="child.type", read_only=True)
    child_unit = serializers.CharField(source="child.unit", read_only=True)
    child_allergen_info = serializers.CharField(
        source="child.allergen_info", read_only=True
    )

    child_ingredients = MaterialIngredientSerializer(
        source="child.material_ingredients", many=True, read_only=True
    )
    child_nutrition_fact = serializers.JSONField(
        source="child.nutrition_fact", read_only=True
    )
    selected_price_readonly = serializers.PrimaryKeyRelatedField(
        source="selected_price", read_only=True
    )
    selected_quote_info = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = BOM
        fields = [
            "id",
            "child",  # 子物料的 ID
            "child_code",  # 子物料代號
            "child_name",  # 子物料名稱
            "child_type",  # 子物料類型 (RAW, SEMI...)
            "child_unit",  # 子物料單位 (KG, G...)
            "child_nutrition_fact",  # 子物料的營養素
            "child_allergen_info",
            "child_ingredients",
            "base_quantity",  # 配方基數
            "quantity_required",  # 需求數量
            "remark",  # 原物料備註
            "is_active",
            "set_cost",
            "selected_price_readonly",
            "selected_quote_info",
        ]

    def get_selected_quote_info(self, obj):
        if not obj.selected_price:
            return None

        quotation = obj.selected_price.quotation
        today = timezone.now().date()

        is_expired = False
        if quotation and quotation.valid_until and quotation.valid_until < today:
            is_expired = True

        return {
            "id": obj.selected_price.id,
            "provider_name": quotation.provider.name
            if quotation and quotation.provider
            else "未知廠商",
            "valid_until": quotation.valid_until.strftime("%Y-%m-%d")
            if quotation and quotation.valid_until
            else None,
            "is_expired": is_expired,
        }


class NutritionSnapshotSerializer(serializers.ModelSerializer):
    material_code = serializers.CharField(source="material.code", read_only=True)
    material_name = serializers.CharField(source="material.name", read_only=True)
    creator_name = serializers.SerializerMethodField()
    reviewer_name = serializers.SerializerMethodField()

    class Meta:
        model = NutritionSnapshot
        fields = [
            "id",
            "material",
            "material_code",
            "material_name",
            "version_num",
            "nutrition_fact",
            "allergen_info",
            "ingredients_text",
            "label_info",
            "status",
            "is_active",
            "created_by",
            "creator_name",
            "reviewed_by",
            "reviewer_name",
            "reviewed_at",
            "review_note",
            "valid_from",
            "valid_until",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "version_num",
            "created_by",
            "reviewed_by",
            "reviewed_at",
            "created_at",
            "updated_at",
        ]

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return ""

    def get_reviewer_name(self, obj):
        if obj.reviewed_by:
            return f"{obj.reviewed_by.last_name}{obj.reviewed_by.first_name}"
        return ""


class MaterialSerializer(serializers.ModelSerializer):
    is_raw_material = serializers.ReadOnlyField()
    estimated_cost = serializers.ReadOnlyField()
    creator_name = serializers.SerializerMethodField()
    product_profiles = ProductProfileSerializer(many=True, read_only=True)
    boms = BOMItemSerializer(source="main_product", many=True, read_only=True)
    ingredients = MaterialIngredientSerializer(
        source="material_ingredients", many=True, required=False
    )
    provider_quotes = serializers.SerializerMethodField()
    nutrition_snapshots = NutritionSnapshotSerializer(many=True, read_only=True)

    class Meta:
        model = Material
        fields = [
            "id",  # 系統 ID
            "code",  # 物料代號
            "name",  # 物料名稱
            "english_name",  # 物料英文名稱
            "phase",  # 物料使用階段 (IN_DEV / IN_PROD)
            "type",  # 物料類型
            "unit",  # 單位
            "estimated_cost",  # 預估成本 (動態計算：三個月加權平均)
            "nutrition_fact",  # 八大營養價值標示
            "allergen_info",  # 過敏原資訊
            "storage_life",  # 保存期限
            "description",  # 描述 (成分來源)
            "product_registration_no",  # 產品登錄號
            "origin",  # 產地
            "product_profiles",  # 關聯成品專屬資訊
            "is_active",  # 是否啟用
            "is_raw_material",  # 是否為原物料
            "pack_capacity",  # PACK 限定：包材容量（KG）
            "sticker_info",
            "is_additive",
            "legal_limit_percent",
            "additive_license_no",
            "license_valid_date",
            "is_in_house",
            "created_by",  # 建立者
            "creator_name",  # 建立者姓名 (自訂方法)
            "created_at",  # 建立時間
            "updated_at",  # 更新時間
            "boms",  # 配方資料
            # ==========================
            # 廠內品管物理指標欄位
            # ==========================
            "qc_standards",
            "storage_method",  # 常溫、冷凍、冷藏
            "dietary_type",  # 葷素判斷
            "ingredients",  # 成分
            "provider_quotes",  # 廠商報價資訊
            "nutrition_snapshots",  # 營養內容歷史紀錄
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def _get_or_create_ingredient_from_raw_material(self, raw_mat, creator=None):
        existing = Ingredient.objects.filter(
            source_material=raw_mat, is_active=True
        ).first()
        if existing:
            return existing

        user = creator or (
            self.context["request"].user
            if self.context.get("request")
            and self.context["request"].user.is_authenticated
            else raw_mat.created_by
        )
        return Ingredient.objects.create(
            name=raw_mat.name,
            source_type="MANUAL",
            nutrition_fact=raw_mat.nutrition_fact or {},
            allergen_info=raw_mat.allergen_info or "",
            is_additive=getattr(raw_mat, "is_additive", False),
            legal_limit_percent=getattr(raw_mat, "legal_limit_percent", None),
            additive_license_no=getattr(raw_mat, "additive_license_no", "") or "",
            license_valid_date=getattr(raw_mat, "license_valid_date", None),
            source_material=raw_mat,
            created_by=user,
        )

    def _normalize_ingredients_input(self, raw_items):
        resolved = []
        for item in raw_items or []:
            if isinstance(item, dict) and item.get("ingredient"):
                resolved.append(item["ingredient"])
                continue

            raw_id = (
                item.get("source_material_id")
                or item.get("raw_material_id")
                or item.get("ingredient_id")
                or item.get("id")
                if isinstance(item, dict)
                else item
            )
            if not raw_id:
                continue

            ing_obj = Ingredient.objects.filter(id=raw_id, is_active=True).first()
            if ing_obj:
                resolved.append(ing_obj)
                continue

            raw_mat = Material.objects.filter(
                id=raw_id, type="RAW", is_active=True
            ).first()
            if raw_mat:
                resolved.append(
                    self._get_or_create_ingredient_from_raw_material(raw_mat)
                )
        return resolved

    def get_provider_quotes(self, obj):
        today = timezone.now().date()

        bound_price_ids = list(
            obj.sub_material.filter(is_active=True, selected_price__isnull=False)
            .values_list("selected_price_id", flat=True)
            .distinct()
        )

        all_prices = (
            obj.provider_prices.filter(is_active=True, quotation__is_active=True)
            .filter(
                Q(quotation__valid_until__gte=today)
                | Q(quotation__valid_until__isnull=True)
                | Q(id__in=bound_price_ids)
            )
            .select_related("quotation", "quotation__provider")
            .order_by("quotation__provider_id", "-quotation__effective_date", "-id")
        )

        res = {}
        for pq in all_prices:
            pid = pq.quotation.provider_id
            is_expired = bool(
                pq.quotation.valid_until and pq.quotation.valid_until < today
            )

            quote_data = {
                "id": pq.id,
                "provider_name": pq.quotation.provider.name
                if pq.quotation.provider
                else "未知",
                "price": float(pq.price) if pq.price else 0.0,
                "effective_date": pq.quotation.effective_date.strftime("%Y-%m-%d"),
                "valid_until": pq.quotation.valid_until.strftime("%Y-%m-%d")
                if pq.quotation.valid_until
                else "永久有效",
                "is_expired": is_expired,
            }

            if pq.id in bound_price_ids:
                res[f"bound_{pq.id}"] = quote_data
            else:
                if pid not in res:
                    res[pid] = quote_data

        return sorted(res.values(), key=lambda x: x["price"])

    def to_internal_value(self, data):
        mutable_data = data.copy()

        if mutable_data.get("license_valid_date") == "":
            mutable_data["license_valid_date"] = None

        return super().to_internal_value(mutable_data)

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"

    def get_estimated_cost(self, obj):
        if hasattr(obj, "annotated_estimated_cost"):
            return round(obj.annotated_estimated_cost, 4)
        return obj.estimated_cost

    def create(self, validated_data):
        ingredients_data = validated_data.pop("material_ingredients", [])

        material = super().create(validated_data)

        for item in ingredients_data:
            MaterialIngredient.objects.create(
                material=material, ingredient=item["ingredient"], is_active=True
            )

        if ingredients_data:
            material.recalculate_from_ingredients()

        return material

    def update(self, instance, validated_data):
        ingredients_data = validated_data.pop("material_ingredients", None)

        # 🌟 1. 在更新前，先擷取舊的 QC 標準
        old_qc_standards = instance.qc_standards or []

        # 執行原本的更新動作
        instance = super().update(instance, validated_data)

        # 🌟 2. 取得更新後的新 QC 標準
        new_qc_standards = instance.qc_standards or []

        # 🌟 3. 比對 ID，找出「名稱被修改」的項目
        name_changes = {}
        for new_qc in new_qc_standards:
            new_id = new_qc.get("id")
            new_name = new_qc.get("name")
            if not new_id or not new_name:
                continue

            for old_qc in old_qc_standards:
                if old_qc.get("id") == new_id:
                    old_name = old_qc.get("name")
                    if old_name and old_name != new_name:
                        name_changes[old_name] = new_name
                    break

        # 🌟 4. 如果有發現名稱異動，執行聯動更新 (Cascade Update)
        if name_changes:
            production_orders = ProductionOrder.objects.filter(product=instance)
            po_to_update = []
            for po in production_orders:
                po_metrics = po.qc_metrics or []
                is_updated = False
                for metric in po_metrics:
                    old_name = metric.get("name")
                    if old_name in name_changes:
                        metric["name"] = name_changes[old_name]
                        is_updated = True

                if is_updated:
                    po.qc_metrics = po_metrics
                    po_to_update.append(po)

            if po_to_update:
                ProductionOrder.objects.bulk_update(po_to_update, ["qc_metrics"])

            batch_qc_records = BatchQCRecord.objects.filter(material=instance)
            qc_to_update = []
            for qc_record in batch_qc_records:
                qc_metrics = qc_record.qc_metrics or []
                is_updated = False
                for metric in qc_metrics:
                    old_name = metric.get("name")
                    if old_name in name_changes:
                        metric["name"] = name_changes[old_name]
                        is_updated = True

                if is_updated:
                    qc_record.qc_metrics = qc_metrics
                    qc_to_update.append(qc_record)

            if qc_to_update:
                BatchQCRecord.objects.bulk_update(qc_to_update, ["qc_metrics"])

        if ingredients_data is not None:
            incoming_ingredients = [item["ingredient"] for item in ingredients_data]
            incoming_ingredient_ids = [ing.id for ing in incoming_ingredients]

            existing_associations = instance.material_ingredients.all()
            existing_mapping = {
                assoc.ingredient_id: assoc for assoc in existing_associations
            }

            for existing_id, assoc in existing_mapping.items():
                if existing_id not in incoming_ingredient_ids:
                    if assoc.is_active:
                        assoc.is_active = False
                        assoc.save(update_fields=["is_active"])
                else:
                    if not assoc.is_active:
                        assoc.is_active = True
                        assoc.save(update_fields=["is_active"])

            for incoming_ing in incoming_ingredients:
                if incoming_ing.id not in existing_mapping:
                    MaterialIngredient.objects.create(
                        material=instance, ingredient=incoming_ing, is_active=True
                    )

            instance.recalculate_from_ingredients()

        return instance


class PurchaseRequisitionItemSimpleSerializer(serializers.ModelSerializer):
    requisition_id = serializers.ReadOnlyField(source="requisition.id")

    class Meta:
        model = PurchaseRequisitionItem
        fields = [
            "id",
            "requisition_id",
            "total_received_qty",
            "is_fully_received",
            "quantity",
            "remark",
        ]


class BatchInventoryLogSimpleSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)
    user_name = serializers.SerializerMethodField()

    class Meta:
        model = BatchInventoryLog
        fields = [
            "id",
            "username",
            "user_name",
            "action_detail",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def get_user_name(self, obj):
        if obj.user:
            return (
                f"{obj.user.last_name}{obj.user.first_name}".strip()
                or obj.user.username
            )
        return "系統"


class BatchInventorySerializer(serializers.ModelSerializer):
    material_id = serializers.CharField(source="material.id", read_only=True)
    material_name = serializers.CharField(source="material.name", read_only=True)
    unit = serializers.CharField(source="material.unit", read_only=True)
    material_type = serializers.CharField(source="material.type", read_only=True)
    disposal_type_display = serializers.CharField(
        source="get_disposal_type_display", read_only=True
    )
    logs = BatchInventoryLogSimpleSerializer(many=True, read_only=True)
    source_pr_item_id = serializers.PrimaryKeyRelatedField(
        queryset=PurchaseRequisitionItem.objects.all(),
        source="source_pr_item",
        required=False,
        allow_null=True,
        write_only=True,
    )
    source_pr_item_detail = PurchaseRequisitionItemSimpleSerializer(
        source="source_pr_item", read_only=True
    )

    class Meta:
        model = BatchInventory
        fields = [
            "id",
            "material",
            "batch_number",
            "original_qty",
            "remaining_qty",
            "received_date",
            "expiration_date",
            "adjustment_type",
            "adjustment_qty",
            "disposal_type",
            "return_type",
            "return_amount",
            "return_qty",
            "disposal_type_display",
            "logs",
            "is_active",
            "created_by",
            "created_at",
            "updated_at",
            "material_id",
            "material_name",
            "material_type",
            "unit",
            "in_stock_spec",
            "package_qty",
            "aux_unit",
            "aux_quantity",
            "note",
            "source_pr_item",
            "source_pr_item_id",
            "source_pr_item_detail",
        ]
        read_only_fields = [
            "id",
            "disposal_type",
            "disposal_type_display",
            "logs",
            "created_at",
            "updated_at",
            "created_by",
        ]


class BOMMaterialMinimalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Material
        fields = [
            "id",
            "code",
            "name",
            "type",
            "unit",
            "pack_capacity",
            "qc_standards",
            "sticker_info",
            "is_in_house",
        ]


class BOMSerializer(serializers.ModelSerializer):
    parent = BOMMaterialMinimalSerializer(read_only=True)
    child = BOMMaterialMinimalSerializer(read_only=True)
    parent_id = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.all(), source="parent", write_only=True
    )
    child_id = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.all(), source="child", write_only=True
    )

    selected_price_id = serializers.PrimaryKeyRelatedField(
        queryset=MaterialProviderPrice.objects.all(),
        source="selected_price",
        write_only=True,
        required=False,
        allow_null=True,
    )
    selected_price_readonly = serializers.PrimaryKeyRelatedField(
        source="selected_price", read_only=True
    )

    class Meta:
        model = BOM
        fields = [
            "id",
            "parent",
            "child",
            "parent_id",
            "child_id",
            "base_quantity",
            "quantity_required",
            "remark",
            "set_cost",
            "is_active",
            "created_at",
            "updated_at",
            "selected_price_id",
            "selected_price_readonly",
            "sequence_num",
        ]

    def get_selected_quote_info(self, obj):
        if not obj.selected_price:
            return None

        quotation = obj.selected_price.quotation
        today = timezone.now().date()

        is_expired = False
        if quotation and quotation.valid_until and quotation.valid_until < today:
            is_expired = True

        return {
            "id": obj.selected_price.id,
            "provider_name": quotation.provider.name
            if quotation and quotation.provider
            else "未知廠商",
            "valid_until": quotation.valid_until.strftime("%Y-%m-%d")
            if quotation and quotation.valid_until
            else None,
            "is_expired": is_expired,
        }

    def _get_additive_contributions(self, material, current_ratio):
        """
        遞迴函數：計算傳入的 material (包含其子件) 會貢獻多少添加物比例
        透過 MaterialIngredient 關聯到 Ingredient 模型來判斷
        """
        additives = {}

        # 1. 撈取該原料底下的所有「有效、且有設定上限的法定添加物」
        active_mat_ings = material.material_ingredients.filter(
            is_active=True,
            ingredient__is_active=True,
            ingredient__is_additive=True,
            ingredient__legal_limit_percent__isnull=False,
        ).select_related("ingredient")

        for mat_ing in active_mat_ings:
            ing = mat_ing.ingredient
            # 使用成分的 ID 當作 key，確保不同原料含有同種成分時能正確加總
            ing_key = f"ing_{ing.id}"

            if ing_key not in additives:
                additives[ing_key] = {
                    "name": ing.name,
                    "limit": Decimal(str(ing.legal_limit_percent)),
                    "ratio": Decimal(str(current_ratio)),
                }
            else:
                additives[ing_key]["ratio"] += Decimal(str(current_ratio))

        # 2. 如果是半成品，遞迴往下挖
        if material.type == "SEMI":
            semi_boms = material.main_product.filter(is_active=True).select_related(
                "child"
            )

            if semi_boms.exists():
                semi_base_qty = semi_boms.first().base_quantity
                for bom in semi_boms:
                    child_ratio = Decimal(str(current_ratio)) * (
                        bom.quantity_required / semi_base_qty
                    )
                    child_adds = self._get_additive_contributions(
                        bom.child, child_ratio
                    )

                    for code, data in child_adds.items():
                        if code in additives:
                            additives[code]["ratio"] += data["ratio"]
                        else:
                            additives[code] = data

        return additives

    def _check_additive_limits(
        self, parent, child, base_qty, qty_required, exclude_bom_id=None
    ):
        """
        核心驗算邏輯：計算加入此筆明細後，總配方是否會超標
        """
        base_qty = Decimal(str(base_qty))
        qty_required = Decimal(str(qty_required))

        if base_qty <= 0:
            raise ValidationError({"base_quantity": ["基準產量必須大於 0"]})

        current_item_ratio = qty_required / base_qty
        new_additives = self._get_additive_contributions(child, current_item_ratio)

        if not new_additives:
            return

        existing_boms = parent.main_product.filter(is_active=True).select_related(
            "child"
        )

        if exclude_bom_id:
            existing_boms = existing_boms.exclude(id=exclude_bom_id)

        total_additives = new_additives.copy()

        for bom in existing_boms:
            bom_ratio = bom.quantity_required / bom.base_quantity
            existing_adds = self._get_additive_contributions(bom.child, bom_ratio)

            for code, data in existing_adds.items():
                if code in total_additives:
                    total_additives[code]["ratio"] += data["ratio"]
                else:
                    total_additives[code] = data

        for code, data in total_additives.items():
            usage_percent = data["ratio"] * Decimal(100)
            if usage_percent > data["limit"]:
                raise ValidationError(
                    {
                        "non_field_errors": [
                            f"後端防護阻擋：添加物【{data['name']}】總佔比 ({usage_percent.quantize(Decimal('0.00'))}%) 已超過法定安全上限 {data['limit']}%！"
                        ]
                    }
                )

    @transaction.atomic
    def create(self, validated_data):
        parent = Material.objects.select_for_update().get(
            id=validated_data["parent"].id
        )

        self._check_additive_limits(
            parent=parent,
            child=validated_data["child"],
            base_qty=validated_data["base_quantity"],
            qty_required=validated_data["quantity_required"],
        )

        bom_instance = super().create(validated_data)
        bom_instance.parent.recalculate_from_ingredients()

        return bom_instance

    @transaction.atomic
    def update(self, instance, validated_data):
        parent_id = validated_data.get("parent", instance.parent).id
        parent = Material.objects.select_for_update().get(id=parent_id)

        self._check_additive_limits(
            parent=parent,
            child=validated_data.get("child", instance.child),
            base_qty=validated_data.get("base_quantity", instance.base_quantity),
            qty_required=validated_data.get(
                "quantity_required", instance.quantity_required
            ),
            exclude_bom_id=instance.id,
        )

        updated_instance = super().update(instance, validated_data)
        updated_instance.parent.recalculate_from_ingredients()

        return updated_instance


class CustomerOrderSerializer(serializers.ModelSerializer):
    product_id = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.all(), source="product", write_only=True
    )

    mrp_id = serializers.PrimaryKeyRelatedField(
        queryset=MaterialRequirementPlan.objects.all(),
        source="mrp",
        write_only=True,
        required=False,
        allow_null=True,
    )

    package_items = serializers.SerializerMethodField()
    logistics_info = serializers.JSONField(required=False, default=dict)

    class Meta:
        model = CustomerOrder
        fields = "__all__"
        read_only_fields = ["created_by", "product", "mrp"]

    def get_package_items(self, obj):
        """
        展開該訂單的包材明細：
        以產品對應的 PackageOrder 為基底，若訂單有特別指定內外箱，則覆蓋之。
        """
        if not obj.product or obj.product.type != "PRODUCT":
            return []

        # 🌟 修正：透過中介表找出對應的包裝單
        relation = obj.product.package_relations.filter(is_active=True).first()
        po = relation.package_order if relation else None

        if not po or not po.packaging_info:
            return []

        logistics = obj.logistics_info or {}
        custom_outer_id = logistics.get("outer_pack_id")
        custom_inner_id = logistics.get("inner_pack_id")

        results = []
        for item in po.packaging_info:
            layer = item.get("layer")
            mat_id = item.get("material_id")

            if layer == "outer" and custom_outer_id:
                mat_id = custom_outer_id
            elif layer == "inner" and custom_inner_id:
                mat_id = custom_inner_id

            qty_per_unit = float(item.get("qty") or 1)

            if mat_id:
                mat = Material.objects.filter(id=mat_id).first()
                if mat and mat.type in ["PACK", "STICKER", "OTHER"]:
                    results.append(
                        {
                            "product_code": mat.code,
                            "product_name": mat.name,
                            "quantity": float(obj.quantity or 0) * qty_per_unit,
                            "unit": mat.unit,
                        }
                    )
        return results


class MaterialRequirementPlanSerializer(serializers.ModelSerializer):
    used_batch_number = serializers.SerializerMethodField()
    product_name = serializers.ReadOnlyField(source="product.name")
    product_code = serializers.ReadOnlyField(source="product.code")
    unit = serializers.ReadOnlyField(source="product.unit")
    created_at = serializers.DateTimeField(format="%Y-%m-%d %H:%M:%S", read_only=True)

    customer_orders = CustomerOrderSerializer(many=True, read_only=True)

    class Meta:
        model = MaterialRequirementPlan
        fields = [
            "id",
            "mrp_id",
            "parent_id",
            "vendor_info",
            "batch_inventory_info",
            "customer_orders",
            "product_id",
            "product_name",
            "product_code",
            "used_batch_number",
            "unit",
            "status",
            "is_active",
            "required_qty",
            "created_by",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["created_at", "updated_at"]

    def validate_required_qty(self, value):
        if value <= 0:
            raise serializers.ValidationError("需求數量必須大於零。")
        return value

    def validate_batch_inventory_info(self, value):
        if not value:
            return value

        if isinstance(value, dict):
            value = list(value.values())
        elif not isinstance(value, list):
            raise serializers.ValidationError("批號分配資訊必須是 JSON 陣列格式。")

        for mat_info in value:
            if not isinstance(mat_info, dict):
                raise serializers.ValidationError("物料的資料結構錯誤。")

            batches = mat_info.get("batches", [])
            if not isinstance(batches, list):
                raise serializers.ValidationError("物料的批號資料必須是陣列格式。")

            for batch in batches:
                used = batch.get("used", 0)
                batch_number = batch.get("batch_number", "未知批號")

                if used == "":
                    used = 0

                try:
                    used_qty = float(used)
                    available_qty = float(batch.get("available", 0))
                except (ValueError, TypeError):
                    raise serializers.ValidationError(
                        f"批號 {batch_number} 的數量格式錯誤，必須是數字。"
                    )

                if used_qty < 0:
                    raise serializers.ValidationError(
                        f"批號 {batch_number} 的使用量不能為負數。"
                    )

                if used_qty > available_qty + 0.0001:
                    raise serializers.ValidationError(
                        f"批號 {batch_number} 的使用量 ({used_qty}) 不可大於剩餘可用量 ({available_qty})。"
                    )
        return value

    def get_used_batch_number(self, obj):
        batch = (
            BatchInventory.objects.filter(material_id=obj.product, is_active=True)
            .order_by("-created_at")
            .first()
        )
        if batch:
            return batch.batch_number
        return ""


class ProductionLogSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = ProductionLog
        fields = ["id", "production_order", "username", "action_detail", "created_at"]
        read_only_fields = ["id", "created_at"]


class SimpleProductSerializer(serializers.ModelSerializer):
    spec = serializers.SerializerMethodField()
    sales_price = serializers.SerializerMethodField()
    sales_unit = serializers.SerializerMethodField()
    sales_pack_unit = serializers.SerializerMethodField()
    sales_unit_quantity = serializers.SerializerMethodField()
    sales_pack_quantity = serializers.SerializerMethodField()

    class Meta:
        model = Material
        fields = [
            "id",
            "code",
            "name",
            "type",
            "unit",
            "spec",
            "sales_price",
            "sales_unit",
            "sales_pack_unit",
            "sales_unit_quantity",
            "sales_pack_quantity",
            "qc_standards",
            "storage_life",
            "allergen_info",
            "storage_method",
            "nutrition_fact",
            "origin",
            "is_in_house",
        ]

    def _get_po(self, obj):
        relation = obj.package_relations.filter(is_active=True).first()
        return relation.package_order if relation else None

    def _get_profile(self, obj):
        return obj.product_profiles.first()

    def get_spec(self, obj):
        po = self._get_po(obj)
        return po.spec if po else None

    def get_sales_price(self, obj):
        profile = self._get_profile(obj)
        return str(profile.sales_price) if profile and profile.sales_price else None

    def get_sales_unit(self, obj):
        po = self._get_po(obj)
        return po.sales_unit if po else "-"

    def get_sales_pack_unit(self, obj):
        po = self._get_po(obj)
        return po.sales_pack_unit if po else "-"

    def get_sales_unit_quantity(self, obj):
        po = self._get_po(obj)
        return str(po.sales_unit_quantity) if po else "0"

    def get_sales_pack_quantity(self, obj):
        po = self._get_po(obj)
        return str(po.sales_pack_quantity) if po else "0"


class ProductionOrderSerializer(serializers.ModelSerializer):
    product_profile = SimpleProductSerializer(source="product", read_only=True)
    used_batch_number = serializers.SerializerMethodField()
    creator_name = serializers.SerializerMethodField()
    is_fully_delivered = serializers.BooleanField(read_only=True)
    remaining_qty = serializers.DecimalField(
        max_digits=15, decimal_places=4, read_only=True
    )
    merge_group_id = serializers.SerializerMethodField(read_only=True)
    active_nutrition_snapshot = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = ProductionOrder
        fields = [
            "id",
            "order_number",
            "parent_id",
            "used_batch_number",
            "product_id",
            "product_profile",
            "target_qty",
            "actual_qty",
            "is_completed",
            "completed_date",
            "materials_info",
            "vendor_info",
            "is_fully_delivered",
            "remaining_qty",
            "delivery_notes",
            "created_by",
            "creator_name",
            "created_at",
            "updated_at",
            "is_active",
            "qc_metrics",
            "qc_passed",
            "is_in_house",
            "active_nutrition_snapshot",
            "merge_group_id",
        ]

    def get_merge_group_id(self, obj):
        membership = (
            obj.merge_memberships.filter(is_active=True, group__is_active=True)
            .only("group_id")
            .first()
        )
        return membership.group_id if membership else None

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"

    def get_used_batch_number(self, obj):
        batch = (
            BatchInventory.objects.filter(material_id=obj.product_id, is_active=True)
            .order_by("-created_at")
            .first()
        )
        if batch:
            return batch.batch_number
        return ""

    def get_active_nutrition_snapshot(self, obj):
        today = timezone.now().date()

        snapshots = NutritionSnapshot.objects.filter(
            Q(valid_until__isnull=True) | Q(valid_until__gte=today),
            Q(valid_from__isnull=False) & Q(valid_from__lte=today),
            material_id=obj.product_id,
            is_active=True,
            status="APPROVED",
        ).order_by("-created_at")

        active_snap = None
        for snap in snapshots:
            from_date = snap.valid_from
            until_date = snap.valid_until

            if from_date and today < from_date:
                continue
            if until_date and today > until_date:
                continue

            active_snap = snap
            break

        if not active_snap:
            return None

        return {
            "id": active_snap.id,
            "version_num": active_snap.version_num,
            "nutrition_fact": active_snap.nutrition_fact,
            "allergen_info": active_snap.allergen_info,
            "ingredients_text": active_snap.ingredients_text,
            "label_info": active_snap.label_info or {},
        }


class ProductionOrderMergeMemberSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(
        source="production_order.order_number", read_only=True
    )
    product_id = serializers.IntegerField(
        source="production_order.product_id", read_only=True
    )
    product_name = serializers.CharField(
        source="production_order.product.name", read_only=True
    )
    target_qty = serializers.DecimalField(
        source="production_order.target_qty",
        max_digits=15,
        decimal_places=4,
        read_only=True,
    )

    class Meta:
        model = ProductionOrderMergeMember
        fields = [
            "id",
            "group",
            "production_order",
            "order_number",
            "product_id",
            "product_name",
            "target_qty",
            "is_active",
            "created_at",
        ]
        read_only_fields = ["id", "group", "created_at"]


class ProductionOrderMergeGroupSerializer(serializers.ModelSerializer):
    members = serializers.SerializerMethodField(read_only=True)
    production_order_ids = serializers.PrimaryKeyRelatedField(
        queryset=ProductionOrder.objects.filter(is_active=True),
        many=True,
        write_only=True,
        required=True,
    )

    class Meta:
        model = ProductionOrderMergeGroup
        fields = [
            "id",
            "is_active",
            "created_at",
            "members",
            "production_order_ids",
        ]
        read_only_fields = ["id", "created_at"]

    def get_members(self, obj):
        active_members = obj.members.filter(is_active=True).select_related(
            "production_order", "production_order__product"
        )
        return ProductionOrderMergeMemberSerializer(active_members, many=True).data

    def validate_production_order_ids(self, orders):
        if len(orders) < 2:
            raise serializers.ValidationError("併單至少需要選擇兩張生產單。")
        product_ids = {o.product_id for o in orders}
        if len(product_ids) > 1:
            raise serializers.ValidationError("併單只能選擇相同產品的生產單。")
        for o in orders:
            if o.product.type != "PRODUCT":
                raise serializers.ValidationError(
                    f"生產單 {o.order_number} 的產品類型不是 PRODUCT，無法併單。"
                )
        return orders

    @transaction.atomic
    def create(self, validated_data):
        orders = validated_data.pop("production_order_ids", [])
        group = ProductionOrderMergeGroup.objects.create(**validated_data)
        ProductionOrderMergeMember.objects.bulk_create(
            [
                ProductionOrderMergeMember(group=group, production_order=order)
                for order in orders
            ]
        )
        return group


class VendorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Vendor
        fields = [
            "id",
            "name",
            "code",
            "tax_id",
            "should_impose_tax",
            "needs_changeover_fee",
            "needs_shipping_fee",
            "address",
            "phone",
            "contact_person",
            "is_deleted",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "is_deleted", "created_at", "updated_at"]


class CustomTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(self, user):
        token = super().get_token(user)
        token["username"] = user.username
        if hasattr(user, "profile"):
            token["department"] = user.profile.department
        else:
            token["department"] = None
        return token

    def validate(self, attrs):
        data = super().validate(attrs)

        user = self.user
        user_data = {
            "id": user.id,
            "username": user.username,
            "department": user.profile.department if hasattr(user, "profile") else None,
            "is_active": user.is_active,
        }

        return {
            "refresh": data["refresh"],
            "access": data["access"],
            "user": user_data,
        }


class PurchaseRequisitionItemSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    material_id = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.all(), source="material"
    )
    material_provider_id = serializers.PrimaryKeyRelatedField(
        queryset=MaterialProvider.objects.all(),
        source="material_provider",
        required=False,
        allow_null=True,
    )
    purchased_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=True
    )

    material_name = serializers.ReadOnlyField()
    provider_name = serializers.SerializerMethodField()

    generated_batches = BatchInventorySerializer(many=True, read_only=True)
    total_received_qty = serializers.DecimalField(
        max_digits=15, decimal_places=4, read_only=True
    )
    is_fully_received = serializers.BooleanField(read_only=True)

    class Meta:
        model = PurchaseRequisitionItem
        fields = [
            "id",
            "material_id",
            "quantity",
            "unit",
            "expected_delivery_date",
            "material_provider_id",
            "provider_name",
            "remark",
            "purchased_price",
            "material_name",
            "in_stock_spec",
            "package_qty",
            "aux_unit",
            "aux_quantity",
            "generated_batches",
            "total_received_qty",
            "is_fully_received",
            "is_done",
        ]

    def get_provider_name(self, obj):
        if obj.material_provider:
            return obj.material_provider.name
        return ""


class PurchaseInvoiceItemSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    pr_item = serializers.PrimaryKeyRelatedField(
        queryset=PurchaseRequisitionItem.objects.all(),
        required=False,
        allow_null=True,
    )
    pr_item_id = serializers.PrimaryKeyRelatedField(
        queryset=PurchaseRequisitionItem.objects.all(),
        source="pr_item",
        required=False,
        allow_null=True,
        write_only=True,
    )

    class Meta:
        model = PurchaseInvoiceItem
        fields = [
            "id",
            "pr_item",
            "pr_item_id",
            "item_name",
            "quantity",
            "unit",
            "unit_price",
            "subtotal",
            "remark",
            "is_active",
        ]


class PurchaseInvoiceSerializer(serializers.ModelSerializer):
    items = PurchaseInvoiceItemSerializer(many=True, required=False)
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    creator_name = serializers.SerializerMethodField()

    requisition_ids = serializers.PrimaryKeyRelatedField(
        queryset=PurchaseRequisition.objects.filter(is_active=True),
        source="requisitions",
        many=True,
        required=False,
    )

    class Meta:
        model = PurchaseInvoice
        fields = [
            "id",
            "invoice_number",
            "invoice_date",
            "period",
            "buyer_title",
            "buyer_tax_id",
            "provider",
            "provider_name",
            "requisition_ids",
            "untaxed_amount",
            "tax_amount",
            "total_amount",
            "note",
            "items",
            "is_active",
            "created_by",
            "creator_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["items"] = PurchaseInvoiceItemSerializer(
            instance.items.filter(is_active=True), many=True
        ).data
        return data

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        requisitions = validated_data.pop("requisitions", [])

        # 若整月多張進貨單開同一張發票號碼，自動查找既有發票並追加綁定進貨單
        invoice_number = validated_data.get("invoice_number", "").strip()
        existing_invoice = PurchaseInvoice.objects.filter(
            invoice_number=invoice_number, is_active=True
        ).first()

        if existing_invoice:
            for attr, val in validated_data.items():
                setattr(existing_invoice, attr, val)
            existing_invoice.save()
            if requisitions:
                existing_invoice.requisitions.add(*requisitions)
            invoice = existing_invoice
        else:
            invoice = PurchaseInvoice.objects.create(**validated_data)
            if requisitions:
                invoice.requisitions.set(requisitions)

        if items_data:
            for item_data in items_data:
                item_data.pop("id", None)
                PurchaseInvoiceItem.objects.create(invoice=invoice, **item_data)

        return invoice

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        requisitions = validated_data.pop("requisitions", None)

        instance = super().update(instance, validated_data)

        if requisitions is not None:
            instance.requisitions.set(requisitions)

        if items_data is not None:
            existing_items = {
                item.id: item for item in instance.items.filter(is_active=True)
            }
            incoming_ids = set()

            for item_data in items_data:
                item_id = item_data.get("id")
                if item_id and item_id in existing_items:
                    incoming_ids.add(item_id)
                    existing_item = existing_items[item_id]
                    for attr, val in item_data.items():
                        setattr(existing_item, attr, val)
                    existing_item.save()
                else:
                    item_data.pop("id", None)
                    PurchaseInvoiceItem.objects.create(invoice=instance, **item_data)

            for existing_id, existing_item in existing_items.items():
                if existing_id not in incoming_ids:
                    existing_item.is_active = False
                    existing_item.save(update_fields=["is_active"])

        return instance


class PurchaseRequisitionSerializer(serializers.ModelSerializer):
    items = PurchaseRequisitionItemSerializer(many=True)
    grand_total = serializers.DecimalField(
        max_digits=15, decimal_places=2, read_only=True
    )
    unpaid_amount = serializers.DecimalField(
        max_digits=15, decimal_places=2, read_only=True
    )
    is_fully_paid = serializers.BooleanField(read_only=True)
    payment_status = serializers.CharField(read_only=True)

    invoices = serializers.SerializerMethodField(read_only=True)
    invoices_payload = PurchaseInvoiceSerializer(
        many=True, write_only=True, required=False
    )

    class Meta:
        model = PurchaseRequisition
        fields = "__all__"

    def get_invoices(self, obj):
        active_invoices = obj.invoices.filter(is_active=True).prefetch_related("items")
        return PurchaseInvoiceSerializer(active_invoices, many=True).data


class DeliveryNoteSerializer(serializers.ModelSerializer):
    net_grand_total = serializers.DecimalField(
        max_digits=15, decimal_places=2, read_only=True
    )
    unpaid_amount = serializers.DecimalField(
        max_digits=15, decimal_places=2, read_only=True
    )
    is_fully_paid = serializers.BooleanField(read_only=True)
    payment_status = serializers.CharField(read_only=True)
    updated_at = serializers.DateTimeField(format="%Y-%m-%d %H:%M:%S", read_only=True)

    class Meta:
        model = DeliveryNote
        fields = "__all__"
        read_only_fields = [
            "id",
            "note_number",
            "created_by",
            "created_at",
            "updated_at",
        ]

    def validate_return_amount(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("應退金額不得為負數。")
        return value

    def validate_return_qty(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("退回庫存量不得為負數。")
        return value

    def validate_return_items(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("退貨品項必須為陣列格式。")
        return value

    def to_representation(self, instance):
        response = super().to_representation(instance)

        if instance.production_order:
            response["production_order_detail"] = ProductionOrderSerializer(
                instance.production_order
            ).data

        return response


# 追蹤追溯主要 API
class RecallReportSerializer(serializers.Serializer):
    material_id = serializers.IntegerField()
    material_name = serializers.CharField()
    material_code = serializers.CharField()

    # 1. 回收原料總量 (異常原料進貨總量/已投入量)
    used_raw_total = serializers.DecimalField(max_digits=15, decimal_places=4)
    # 2. 尚未使用原料總量 (異常原料在庫總量)
    unused_raw_total = serializers.DecimalField(max_digits=15, decimal_places=4)
    # 3. 產品生產總量 (牽涉到的成品總重量)
    total_produced_product = serializers.DecimalField(max_digits=15, decimal_places=4)
    # 4. 尚未出貨產品總量 (各品項在庫總量)
    total_in_stock_product = serializers.DecimalField(max_digits=15, decimal_places=4)
    # 5. 下游總出貨總量 (已出貨至下游廠商之總量)
    total_shipped_product = serializers.DecimalField(max_digits=15, decimal_places=4)


class MaterialMinimalSerializer(serializers.ModelSerializer):
    class Meta:
        model = Material
        fields = ["id", "code", "name", "type", "unit", "estimated_cost"]


class CustomerQuotationItemSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    product_detail = MaterialMinimalSerializer(source="product", read_only=True)
    total_cost_per_kg = serializers.DecimalField(
        max_digits=10, decimal_places=2, read_only=True
    )
    calculated_price = serializers.IntegerField(read_only=True)

    outer_pack = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.filter(type__in=["PACK", "OTHER", "STICKER"]),
        required=False,
        allow_null=True,
    )
    inner_pack = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.filter(type__in=["PACK", "OTHER", "STICKER"]),
        required=False,
        allow_null=True,
    )

    class Meta:
        model = CustomerQuotationItem
        fields = [
            "id",
            "product",
            "product_detail",
            "costs_breakdown",
            "spec",
            "pricing_multiplier",
            "final_price_per_kg",
            "total_cost_per_kg",
            "calculated_price",
            "is_active",
            "sales_unit",
            "sales_unit_quantity",
            "sales_pack_unit",
            "sales_pack_quantity",
            "outer_pack",
            "inner_pack",
        ]
        extra_kwargs = {"product": {"write_only": True}}


class CustomerQuotationSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source="customer.name", read_only=True)
    items = CustomerQuotationItemSerializer(many=True)
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = CustomerQuotation
        fields = [
            "id",
            "quotation_number",
            "issue_date",
            "customer",
            "customer_name",
            "status",
            "created_by",
            "created_by_name",
            "created_at",
            "updated_at",
            "is_active",
            "items",
        ]
        read_only_fields = [
            "quotation_number",
            "issue_date",
            "created_by",
            "created_at",
            "updated_at",
        ]

    def get_created_by_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return ""

    def _sync_product_profile(self, item_data, customer):
        """
        🌟 同步更新或建立 ProductProfile 的專屬銷售價格
        """
        material = item_data.get("product")
        if not material:
            return

        sales_price = item_data.get("final_price_per_kg", None)

        profile = ProductProfile.objects.filter(
            material=material, vendor=customer
        ).first()

        if profile:
            profile.sales_price = sales_price
            profile.save(update_fields=["sales_price"])
        else:
            ProductProfile.objects.create(
                material=material,
                vendor=customer,
                sales_price=sales_price,
            )

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        customer = validated_data.get("customer")
        quotation = super().create(validated_data)
        for item_data in items_data:
            self._sync_product_profile(item_data, customer)
            item_data.pop("id", None)
            CustomerQuotationItem.objects.create(quotation=quotation, **item_data)
        return quotation

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        customer = validated_data.get("customer", instance.customer)
        instance = super().update(instance, validated_data)

        if items_data is not None:
            existing_items = {
                item.id: item for item in instance.items.filter(is_active=True)
            }
            incoming_ids = set()
            items_to_update = []
            items_to_delete = []

            for item_data in items_data:
                item_id = item_data.get("id")
                self._sync_product_profile(item_data, customer)

                if item_id and item_id in existing_items:
                    incoming_ids.add(item_id)
                    existing_item = existing_items[item_id]
                    for attr, value in item_data.items():
                        setattr(existing_item, attr, value)
                    items_to_update.append(existing_item)
                else:
                    item_data.pop("id", None)
                    CustomerQuotationItem.objects.create(
                        quotation=instance, **item_data
                    )

            for existing_id, existing_item in existing_items.items():
                if existing_id not in incoming_ids:
                    existing_item.is_active = False
                    items_to_delete.append(existing_item)

            if items_to_delete:
                CustomerQuotationItem.objects.bulk_update(
                    items_to_delete, ["is_active"]
                )

            if items_to_update:
                update_fields = [
                    "spec",
                    "costs_breakdown",
                    "pricing_multiplier",
                    "final_price_per_kg",
                    "sales_unit",
                    "sales_unit_quantity",
                    "sales_pack_unit",
                    "sales_pack_quantity",
                    "outer_pack",
                    "inner_pack",
                ]
                CustomerQuotationItem.objects.bulk_update(
                    items_to_update, update_fields
                )

        return instance


class MaterialProviderPriceSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    material_name = serializers.CharField(source="material.name", read_only=True)
    material_code = serializers.CharField(source="material.code", read_only=True)
    material_unit = serializers.CharField(source="material.unit", read_only=True)

    class Meta:
        model = MaterialProviderPrice
        fields = [
            "id",
            "material",
            "material_name",
            "material_code",
            "material_unit",
            "spec_text",
            "aux_unit",
            "aux_quantity",
            "quoted_price",
            "quoted_unit",
            "price",
            "is_active",
        ]
        read_only_fields = ["quotation"]


class MaterialProviderQuotationSerializer(serializers.ModelSerializer):
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    provider_code = serializers.CharField(source="provider.code", read_only=True)
    items = MaterialProviderPriceSerializer(many=True, required=False)

    class Meta:
        model = MaterialProviderQuotation
        fields = [
            "id",
            "provider",
            "provider_name",
            "provider_code",
            "quote_date",
            "valid_until",
            "effective_date",
            "is_tax_included",
            "remark",
            "is_active",
            "items",
            "created_at",
        ]


class MaterialQCSerializer(serializers.ModelSerializer):
    class Meta:
        model = Material
        fields = ["id", "code", "name", "unit", "qc_standards"]


class BatchQCRecordSerializer(serializers.ModelSerializer):
    batch_number = serializers.CharField(source="batch.batch_number", read_only=True)
    material_info = MaterialQCSerializer(source="material", read_only=True)
    inspector_name = serializers.SerializerMethodField()

    class Meta:
        model = BatchQCRecord
        fields = [
            "id",
            "batch",
            "batch_number",
            "material",
            "material_info",
            "sample_date",
            "test_date",
            "actual_moisture",
            "actual_brix",
            "actual_salt",
            "actual_microbiology",
            "is_passed",
            "remark",
            "inspector",
            "inspector_name",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["inspector"]

    def get_inspector_name(self, obj):
        if obj.inspector:
            return f"{obj.inspector.last_name}{obj.inspector.first_name}"
        return "系統或未指定"


class BOMMaterialDropdownSerializer(serializers.ModelSerializer):
    estimated_cost = serializers.ReadOnlyField()
    ingredients = MaterialIngredientSerializer(
        source="material_ingredients", many=True, read_only=True
    )
    boms = BOMItemSerializer(source="main_product", many=True, read_only=True)
    provider_quotes = serializers.SerializerMethodField()

    class Meta:
        model = Material
        fields = [
            "id",
            "code",
            "name",
            "pack_capacity",
            "type",
            "unit",
            "estimated_cost",
            "provider_quotes",
            "sticker_info",
            "is_in_house",
            "ingredients",  # 添加物安全試算需要
            "nutrition_fact",  # 營養素加總需要
            "boms",  # 半成品遞迴計算需要
        ]

    def get_provider_quotes(self, obj):
        today = timezone.now().date()

        bound_price_ids = list(
            obj.sub_material.filter(is_active=True, selected_price__isnull=False)
            .values_list("selected_price_id", flat=True)
            .distinct()
        )

        all_prices = (
            obj.provider_prices.filter(is_active=True, quotation__is_active=True)
            .filter(
                Q(quotation__valid_until__gte=today)
                | Q(quotation__valid_until__isnull=True)
                | Q(id__in=bound_price_ids)
            )
            .select_related("quotation", "quotation__provider")
            .order_by("quotation__provider_id", "-quotation__effective_date", "-id")
        )

        res = {}
        for pq in all_prices:
            pid = pq.quotation.provider_id
            is_expired = bool(
                pq.quotation.valid_until and pq.quotation.valid_until < today
            )

            quote_data = {
                "id": pq.id,
                "provider_name": pq.quotation.provider.name
                if pq.quotation.provider
                else "未知",
                "price": float(pq.price) if pq.price else 0.0,
                "effective_date": pq.quotation.effective_date.strftime("%Y-%m-%d"),
                "valid_until": pq.quotation.valid_until.strftime("%Y-%m-%d")
                if pq.quotation.valid_until
                else "永久有效",
                "is_expired": is_expired,
            }

            if pq.id in bound_price_ids:
                res[f"bound_{pq.id}"] = quote_data
            else:
                if pid not in res:
                    res[pid] = quote_data

        return sorted(res.values(), key=lambda x: x["price"])


class MiscTransactionRecordSerializer(serializers.ModelSerializer):
    creator_name = serializers.SerializerMethodField()

    class Meta:
        model = MiscTransactionRecord
        fields = [
            "id",
            "transaction_date",
            "transaction_type",
            "sub_category",  # 🌟 新增：次項分類
            "amount",
            "category",
            "note",
            "is_active",
            "created_by",
            "creator_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"


class PaymentMethodDetailSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)

    class Meta:
        model = PaymentMethodDetail
        fields = [
            "id",
            "payment_method",
            "amount",
        ]


class PaymentCheckSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    partner_name = serializers.SerializerMethodField(read_only=True)
    partner_type = serializers.CharField(
        source="payment_record.partner_type", read_only=True
    )

    class Meta:
        model = PaymentCheck
        fields = [
            "id",
            "payment_record",
            "partner_type",
            "partner_name",
            "check_number",
            "received_date",
            "due_date",
            "cleared_date",
            "is_cleared",
            "amount",
            "issuer_bank",
            "note",
            "is_active",
        ]
        read_only_fields = ["payment_record"]

    def get_partner_name(self, obj):
        pr = obj.payment_record
        if not pr:
            return ""
        if pr.partner_type == "CUSTOMER" and pr.customer:
            return pr.customer.name
        if pr.partner_type == "VENDOR" and pr.provider:
            return pr.provider.name
        return ""


class PaymentWriteOffSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    delivery_note_return_type = serializers.CharField(
        source="delivery_note.return_type", read_only=True
    )
    delivery_note_number = serializers.CharField(
        source="delivery_note.note_number", read_only=True
    )
    delivery_note_date = serializers.DateField(
        source="delivery_note.note_date", read_only=True
    )
    delivery_note_grand_total = serializers.DecimalField(
        source="delivery_note.grand_total",
        max_digits=15,
        decimal_places=2,
        read_only=True,
    )
    purchase_requisition_date = serializers.DateField(
        source="purchase_requisition.request_date", read_only=True
    )
    allocated_amount = serializers.DecimalField(
        max_digits=15,
        decimal_places=2,
        required=False,
        default=Decimal("0.00"),
    )

    class Meta:
        model = PaymentWriteOff
        fields = [
            "id",
            "delivery_note",
            "delivery_note_number",
            "delivery_note_return_type",
            "delivery_note_date",
            "delivery_note_grand_total",
            "purchase_requisition",
            "purchase_requisition_date",
            "allocated_amount",
            "created_at",
        ]
        read_only_fields = ["id", "created_at"]


class PaymentRecordSerializer(serializers.ModelSerializer):
    creator_name = serializers.SerializerMethodField()
    customer_name = serializers.CharField(source="customer.name", read_only=True)
    provider_name = serializers.CharField(source="provider.name", read_only=True)

    method_details = PaymentMethodDetailSerializer(many=True, required=False)
    checks = PaymentCheckSerializer(many=True, required=False)
    write_offs = PaymentWriteOffSerializer(many=True, required=False)

    class Meta:
        model = PaymentRecord
        fields = [
            "id",
            "payment_date",
            "partner_type",
            "customer",
            "customer_name",
            "provider",
            "provider_name",
            "amount",
            "payment_method",
            "reference_notes",
            "method_details",
            "checks",
            "write_offs",
            "is_active",
            "created_by",
            "creator_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["checks"] = PaymentCheckSerializer(
            instance.checks.filter(is_active=True), many=True
        ).data
        return data

    def validate(self, data):
        partner_type = data.get(
            "partner_type", getattr(self.instance, "partner_type", None)
        )
        customer = data.get("customer", getattr(self.instance, "customer", None))
        provider = data.get("provider", getattr(self.instance, "provider", None))

        if partner_type == "CUSTOMER" and not customer:
            raise serializers.ValidationError(
                "當對象類型為客戶(收款)時，請指定對應的客戶。"
            )
        if partner_type == "VENDOR" and not provider:
            raise serializers.ValidationError(
                "當對象類型為廠商(付款)時，請指定對應的廠商。"
            )
        return data

    @transaction.atomic
    def create(self, validated_data):
        method_details_data = validated_data.pop("method_details", [])
        checks_data = validated_data.pop("checks", [])
        write_offs_data = validated_data.pop("write_offs", [])

        total_actual_amount = Decimal("0.00")
        active_methods = set()

        # 1. 統計現金與轉帳明細金額
        for md in method_details_data:
            m_type = md.get("payment_method")
            m_amt = Decimal(str(md.get("amount") or "0.00"))
            if m_amt > 0:
                active_methods.add(m_type)
                total_actual_amount += m_amt

        # 2. 統計支票金額，若 method_details 未包含 CHECK 則自動補入一筆彙整明細
        checks_amt_sum = sum(
            (Decimal(str(c.get("amount") or "0.00")) for c in checks_data),
            Decimal("0.00"),
        )
        if checks_amt_sum > 0 and "CHECK" not in active_methods:
            active_methods.add("CHECK")
            total_actual_amount += checks_amt_sum
            method_details_data.append(
                {
                    "payment_method": "CHECK",
                    "amount": checks_amt_sum,
                }
            )

        # 3. 決定主單的 payment_method 與總金額
        if method_details_data or checks_data:
            if len(active_methods) > 1:
                validated_data["payment_method"] = "MIXED"
            elif len(active_methods) == 1:
                validated_data["payment_method"] = list(active_methods)[0]
            validated_data["amount"] = total_actual_amount

        available_pool = Decimal(str(validated_data.get("amount") or "0.00"))
        payment_record = PaymentRecord.objects.create(**validated_data)

        # 4. 建立付款方式明細與支票紀錄
        for md in method_details_data:
            md.pop("id", None)
            if Decimal(str(md.get("amount") or 0)) > 0:
                PaymentMethodDetail.objects.create(payment_record=payment_record, **md)

        for chk in checks_data:
            chk.pop("id", None)
            if not chk.get("received_date"):
                chk["received_date"] = payment_record.payment_date
            PaymentCheck.objects.create(payment_record=payment_record, **chk)

        # 5. 總額水庫依序沖銷單據 (不論哪種付款方式，統一由 available_pool 扣抵)
        written_off_notes = []

        for wo in write_offs_data:
            if available_pool <= Decimal("0.00"):
                break

            wo.pop("id", None)
            dn_obj = wo.get("delivery_note")
            pr_obj = wo.get("purchase_requisition")
            req_allocated = Decimal(str(wo.get("allocated_amount") or "0.00"))

            if dn_obj:
                dn = DeliveryNote.objects.select_for_update().get(id=dn_obj.id)
                unpaid = dn.unpaid_amount
                if unpaid <= Decimal("0.00"):
                    continue

                actual_alloc = (
                    min(req_allocated, unpaid, available_pool)
                    if req_allocated > Decimal("0.00")
                    else min(unpaid, available_pool)
                )

                if actual_alloc > Decimal("0.00"):
                    dn.paid_amount = (dn.paid_amount or Decimal("0.00")) + actual_alloc
                    dn.save(update_fields=["paid_amount"])
                    available_pool -= actual_alloc

                    PaymentWriteOff.objects.create(
                        payment_record=payment_record,
                        delivery_note=dn,
                        allocated_amount=actual_alloc,
                    )
                    status_tag = (
                        "已結清"
                        if dn.is_fully_paid
                        else f"部分銷帳:${actual_alloc}(尚欠:${dn.unpaid_amount})"
                    )
                    written_off_notes.append(f"{dn.note_number}({status_tag})")

            elif pr_obj:
                pr = PurchaseRequisition.objects.select_for_update().get(id=pr_obj.id)
                unpaid = pr.unpaid_amount
                if unpaid <= Decimal("0.00"):
                    continue

                actual_alloc = (
                    min(req_allocated, unpaid, available_pool)
                    if req_allocated > Decimal("0.00")
                    else min(unpaid, available_pool)
                )

                if actual_alloc > Decimal("0.00"):
                    pr.paid_amount = (pr.paid_amount or Decimal("0.00")) + actual_alloc
                    pr.save(update_fields=["paid_amount"])
                    available_pool -= actual_alloc

                    PaymentWriteOff.objects.create(
                        payment_record=payment_record,
                        purchase_requisition=pr,
                        allocated_amount=actual_alloc,
                    )
                    status_tag = (
                        "已結清"
                        if pr.is_fully_paid
                        else f"部分銷帳:${actual_alloc}(尚欠:${pr.unpaid_amount})"
                    )
                    written_off_notes.append(f"PR#{pr.id}({status_tag})")

        if written_off_notes:
            auto_summary = "沖銷單據: " + ", ".join(written_off_notes)
            if payment_record.reference_notes:
                payment_record.reference_notes = (
                    f"{payment_record.reference_notes} | {auto_summary}"
                )
            else:
                payment_record.reference_notes = auto_summary
            payment_record.save(update_fields=["reference_notes"])

        return payment_record


class ProductPackageOrderRelationSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProductPackageOrderRelation
        fields = "__all__"
        read_only_fields = ["created_by", "created_at", "updated_at"]


# 🌟 整理：找到原有的 PackageOrderSerializer，把用不到的 write_only 欄位拔除
class PackageOrderSerializer(serializers.ModelSerializer):
    outer_pack = serializers.SerializerMethodField()
    inner_pack = serializers.SerializerMethodField()

    class Meta:
        model = PackageOrder
        fields = "__all__"
        read_only_fields = ["created_by", "created_at", "updated_at"]

    def get_outer_pack(self, obj):
        for p in obj.packaging_info:
            if p.get("layer") == "outer":
                return p.get("material_id")
        return None

    def get_inner_pack(self, obj):
        for p in obj.packaging_info:
            if p.get("layer") == "inner":
                return p.get("material_id")
        return None

    def to_representation(self, instance):
        data = super().to_representation(instance)

        relation = (
            instance.product_relations.filter(is_active=True)
            .select_related("product", "semi_material")
            .first()
        )

        if relation:
            data["product_id"] = relation.product.id if relation.product else None
            data["product_code"] = relation.product.code if relation.product else ""
            data["product_name"] = relation.product.name if relation.product else ""

            data["semi_material"] = (
                relation.semi_material.id if relation.semi_material else None
            )
            data["semi_material_code"] = (
                relation.semi_material.code if relation.semi_material else ""
            )
            data["semi_material_name"] = (
                relation.semi_material.name if relation.semi_material else ""
            )
        else:
            data["product_id"] = None
            data["product_code"] = ""
            data["product_name"] = ""
            data["semi_material"] = None
            data["semi_material_code"] = ""
            data["semi_material_name"] = ""

        return data


class MaterialShortageItemSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    material_id = serializers.PrimaryKeyRelatedField(
        queryset=Material.objects.filter(is_active=True),
        source="material",
        write_only=True,
    )
    material_code = serializers.CharField(source="material.code", read_only=True)
    material_name = serializers.CharField(source="material.name", read_only=True)
    material_type = serializers.CharField(source="material.type", read_only=True)
    material_unit = serializers.CharField(source="material.unit", read_only=True)
    purchase_requisition_id = serializers.IntegerField(
        source="purchase_requisition.id", read_only=True, allow_null=True
    )

    class Meta:
        model = MaterialShortageItem
        fields = [
            "id",
            "shortage_list",
            "material",
            "material_id",
            "material_code",
            "material_name",
            "material_type",
            "material_unit",
            "required_qty",
            "allocated_qty",
            "shortage_qty",
            "unit",
            "is_purchased",
            "purchase_requisition",
            "purchase_requisition_id",
            "remark",
            "is_active",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "shortage_list",
            "material",
            "purchase_requisition",
            "created_at",
            "updated_at",
        ]


class MaterialShortageListSerializer(serializers.ModelSerializer):
    items = MaterialShortageItemSerializer(many=True, required=False)
    creator_name = serializers.SerializerMethodField()
    source_mrp_id_str = serializers.CharField(
        source="source_mrp.mrp_id", read_only=True, allow_null=True
    )
    customer_order_number = serializers.CharField(
        source="customer_order.order_number", read_only=True, allow_null=True
    )

    class Meta:
        model = MaterialShortageList
        fields = [
            "id",
            "shortage_date",
            "source_mrp",
            "source_mrp_id_str",
            "customer_order",
            "customer_order_number",
            "status",
            "remark",
            "items",
            "is_active",
            "created_by",
            "creator_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "created_by",
            "created_at",
            "updated_at",
        ]

    def get_creator_name(self, obj):
        if obj.created_by:
            return f"{obj.created_by.last_name}{obj.created_by.first_name}"
        return "系統產生"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["items"] = MaterialShortageItemSerializer(
            instance.items.filter(is_active=True).select_related(
                "material", "purchase_requisition"
            ),
            many=True,
        ).data
        return data

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items", [])
        shortage_list = super().create(validated_data)

        for item_data in items_data:
            item_data.pop("id", None)
            item_data.pop("shortage_list", None)
            MaterialShortageItem.objects.create(
                shortage_list=shortage_list, **item_data
            )

        return shortage_list

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        instance = super().update(instance, validated_data)

        if items_data is not None:
            existing_items = {
                item.id: item for item in instance.items.filter(is_active=True)
            }
            incoming_ids = set()

            for item_data in items_data:
                item_id = item_data.get("id")
                item_data.pop("shortage_list", None)
                if item_id and item_id in existing_items:
                    incoming_ids.add(item_id)
                    existing_item = existing_items[item_id]
                    for attr, value in item_data.items():
                        setattr(existing_item, attr, value)
                    existing_item.save()
                else:
                    item_data.pop("id", None)
                    MaterialShortageItem.objects.create(
                        shortage_list=instance, **item_data
                    )

            for existing_id, existing_item in existing_items.items():
                if existing_id not in incoming_ids:
                    existing_item.is_active = False
                    existing_item.save(update_fields=["is_active"])

        return instance


from .models import CompanyBankAccount


class CompanyBankAccountSerializer(serializers.ModelSerializer):
    creator_name = serializers.SerializerMethodField()

    class Meta:
        model = CompanyBankAccount
        fields = [
            "id",
            "bank_code",
            "branch_code",
            "bank_name",
            "branch_name",
            "account_number",
            "account_holder",
            "is_default",
            "note",
            "is_active",
            "created_by",
            "creator_name",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_by", "created_at", "updated_at"]

    def get_creator_name(self, obj):
        if obj.created_by:
            return (
                f"{obj.created_by.last_name}{obj.created_by.first_name}".strip()
                or obj.created_by.username
            )
        return "系統產生"


class CompanyBankAccountWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = CompanyBankAccount
        fields = [
            "bank_code",
            "branch_code",
            "bank_name",
            "branch_name",
            "account_number",
            "account_holder",
            "is_default",
            "note",
            "is_active",
        ]

    def validate_bank_code(self, value):
        cleaned = value.strip()
        if not cleaned.isdigit():
            raise serializers.ValidationError("銀行代號僅能包含數字。")
        return cleaned

    def validate_branch_code(self, value):
        cleaned = value.strip()
        if not cleaned.isdigit():
            raise serializers.ValidationError("銀行分行代號僅能包含數字。")
        return cleaned

    def validate_account_number(self, value):
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("銀行帳號不可為空白。")
        return cleaned

    @transaction.atomic
    def create(self, validated_data):
        if validated_data.get("is_default"):
            CompanyBankAccount.objects.filter(is_active=True, is_default=True).update(
                is_default=False
            )

        return CompanyBankAccount.objects.create(**validated_data)

    @transaction.atomic
    def update(self, instance, validated_data):
        if validated_data.get("is_default"):
            CompanyBankAccount.objects.filter(is_active=True, is_default=True).exclude(
                pk=instance.pk
            ).update(is_default=False)

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        return instance
