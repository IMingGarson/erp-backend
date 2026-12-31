from django.conf import settings
from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from factory.auth.views import (
    AddMockUserView,
    CurrentUserView,
    LoginView,
    LogoutView,
    UserProfileViewSet,
)
from factory.mock import InitMockDataAPIView, InitPurchaseMockDataAPIView
from factory.views import (
    AccountingReportViewSet,
    BatchInventoryViewSet,
    BatchQCRecordViewSet,
    BOMViewSet,
    CompanyBankAccountViewSet,
    CustomerOrderViewSet,
    CustomerQuotationViewSet,
    DeliveryNoteViewSet,
    IngredientViewSet,
    MaterialProviderQuotationViewSet,
    MaterialProviderViewSet,
    MaterialRequirementPlanViewSet,
    MaterialShortageListViewSet,
    MaterialViewSet,
    MiscTransactionRecordViewSet,
    NutritionSnapshotViewSet,
    PackageOrderViewSet,
    PaymentRecordViewSet,
    ProductionOrderMergeGroupViewSet,
    ProductionOrderViewSet,
    ProductPackageOrderRelationViewSet,
    ProductProfileViewSet,
    PurchaseInvoiceViewSet,
    PurchaseRequisitionViewSet,
    TraceViewSet,
    VendorViewSet,
)

router = DefaultRouter(trailing_slash=False)
router.register(
    r"production_orders", ProductionOrderViewSet, basename="production-orders"
)
router.register(r"materials", MaterialViewSet, basename="material")
router.register(r"batches", BatchInventoryViewSet, basename="batch")
router.register(r"boms", BOMViewSet, basename="bom")
router.register(r"vendors", VendorViewSet, basename="vendor")
router.register(r"mrp", MaterialRequirementPlanViewSet, basename="mrp")
router.register(
    r"purchase_requisitions", PurchaseRequisitionViewSet, basename="purchase-requestion"
)
router.register(r"users", UserProfileViewSet, basename="users")
router.register(r"delivery_notes", DeliveryNoteViewSet, basename="delivery-notes")
router.register(r"customer_orders", CustomerOrderViewSet, basename="customer-orders")
router.register(r"abnormality_trace", TraceViewSet, basename="abnormality-trace")
router.register(
    r"material_providers", MaterialProviderViewSet, basename="material-providers"
)
router.register(r"quotations", CustomerQuotationViewSet, basename="quotations")
router.register(r"product_profiles", ProductProfileViewSet, basename="product-profile")
router.register(
    r"provider_quotations",
    MaterialProviderQuotationViewSet,
    basename="provider-material-price",
)
router.register(r"qc_records", BatchQCRecordViewSet, basename="qc-records")
router.register(r"ingredients", IngredientViewSet, basename="ingredient")
router.register(
    r"accounting_report", AccountingReportViewSet, basename="accounting-report"
)
router.register(
    r"misc_trans_record", MiscTransactionRecordViewSet, basename="misc-trans-record"
)
router.register(r"payment_record", PaymentRecordViewSet, basename="payment-record")
router.register(r"package_orders", PackageOrderViewSet, basename="package-orders")
router.register(
    r"nutrition_snapshots", NutritionSnapshotViewSet, basename="nutrition-snapshots"
)
router.register(
    r"product_package_relations",
    ProductPackageOrderRelationViewSet,
    basename="product-package-order-relation",
)
router.register(
    r"purchase_invoices", PurchaseInvoiceViewSet, basename="purchase-invoices"
)
router.register(
    r"shortage_lists", MaterialShortageListViewSet, basename="shortage-lists"
)
router.register(
    r"production_order_merge_groups",
    ProductionOrderMergeGroupViewSet,
    basename="production-order-merge-group",
)
router.register(
    r"company_bank_accounts",
    CompanyBankAccountViewSet,
    basename="company-bank-account",
)
urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include(router.urls)),
    path("api/auth/login", LoginView.as_view(), name="login"),
    path("api/auth/refresh", TokenRefreshView.as_view(), name="refresh"),
    path("api/auth/logout", LogoutView.as_view(), name="logout"),
    path("api/auth/me", CurrentUserView.as_view(), name="me"),
]


dev_urlpatterns = [
    path(
        "api/add-employer-account",
        AddMockUserView.as_view(),
        name="add-employer-account",
    ),
    path("api/init-mock-data", InitMockDataAPIView.as_view(), name="import_sheets"),
    path(
        "api/init-purchased-data",
        InitPurchaseMockDataAPIView.as_view(),
        name="mock-purchase-data",
    ),
]

if getattr(settings, "ENV", "dev") == "dev":
    urlpatterns += dev_urlpatterns
