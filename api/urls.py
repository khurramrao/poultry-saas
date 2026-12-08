from django.urls import path
from api.views import egg_pos_admin_expenses
from api.views import egg_pos_admin_loans, egg_pos_admin_expense_correction
from api.views import sensor, camera, sales, logs, finance_tracker, investor_accounts, eggs, goats, goat_age, egg_pos


from api.views import egg_pos_expiry

from api.views import egg_pos_payroll
from api.views import egg_pos_prebookings
from api.views import egg_pos_sku_report
from api.views import egg_pos_wastage
from api.views import egg_pos_supplier_returns

urlpatterns = [
    path("egg-pos/purchases/returns/", egg_pos_supplier_returns.purchase_returns, name="egg_pos_purchase_returns"),
    path("egg-pos/manual-prebookings/", egg_pos_prebookings.manual_prebookings, name="egg_pos_manual_prebookings"),

    path("egg-pos/payroll/", egg_pos_payroll.payroll, name="egg_pos_payroll"),

    path("sensor-data/", sensor.receive_sensor_data),
path(
    "relay-commands/",
    sensor.get_relay_commands,
    name="get_relay_commands",
),
path(
    "relay-status/",
    sensor.report_relay_states,
    name="report_relay_states",
),

path(
    "relay-control/",
    sensor.relay_control,
    name="relay_control",
),

path(
    "relay-control/<int:relay_id>/set/",
    sensor.set_relay_state,
    name="set_relay_state",
),

path(
    "relay-control/status/",
    sensor.relay_status_snapshot,
    name="relay_status_snapshot",
),

path(
    "relay-control/<int:relay_id>/automation/",
    sensor.relay_automation,
    name="relay_automation",
),
path(
    "relay-control/<int:relay_id>/resume-auto/",
    sensor.resume_relay_auto,
    name="resume_relay_auto",
),
path(
    "relay-control/<int:relay_id>/",
    sensor.relay_detail,
    name="relay_detail",
),
    path("dashboard/", sensor.dashboard, name="dashboard"),
    path("vaccines/<int:batch_id>/", sensor.vaccine_records, name="vaccine_records"),
    path("ownership-shares/", sensor.ownership_shares, name="ownership_shares"),
    path("vaccines/done/<int:record_id>/", sensor.mark_vaccine_done, name="mark_vaccine_done"),
    path("active-batches/", sensor.active_batches, name="active_batches"),
    path("active-batches/close/<int:batch_id>/", sensor.close_batch, name="close_batch"),
    path("profile/", sensor.user_profile, name="user_profile"),
    path("batch/<int:batch_id>/close/", sales.close_batch, name="close_batch"),
    path("batch/<int:batch_id>/sales/", sales.sale_records, name="sale_records"),
    path("meat-sales/", sales.meat_sales_summary, name="meat_sales_summary"),
    path("meat-sales/<int:batch_id>/", sales.meat_sale_detail, name="meat_sale_detail"),
    path("daily-log/", logs.daily_log, name="daily_log"),
    path("eggs/", eggs.egg_dashboard, name="egg_dashboard"),
    path("eggs/cashbook/", eggs.farm_egg_cashbook, name="farm_egg_cashbook"),
    path("eggs/production/add/", eggs.add_egg_production, name="add_egg_production"),
    path("eggs/active-hens/", eggs.active_hens_history, name="active_hens_history"),
    path("eggs/sales/add/", eggs.add_egg_sale, name="add_egg_sale"),
    path("eggs/sales/<int:sale_id>/manage/", eggs.manage_egg_sale, name="manage_egg_sale"),
    path("eggs/damage/add/", eggs.add_egg_damage, name="add_egg_damage"),
    path("egg-pos/", egg_pos.dashboard, name="egg_pos_dashboard"),
    path("egg-pos/inventory/", egg_pos.inventory, name="egg_pos_inventory"),
    path("egg-pos/inventory/wastage/", egg_pos_wastage.wastage, name="egg_pos_wastage"),
    path("egg-pos/inventory/wastage/<int:writeoff_id>/void/", egg_pos_wastage.void_wastage, name="egg_pos_void_wastage"),
    path("egg-pos/inventory/lots/<int:lot_id>/expiry/", egg_pos_expiry.correct_lot_expiry, name="egg_pos_lot_expiry"),

    path("egg-pos/products/", egg_pos.products, name="egg_pos_products"),
    path("egg-pos/suppliers/", egg_pos.suppliers, name="egg_pos_suppliers"),
    path("egg-pos/suppliers/<int:supplier_id>/", egg_pos.supplier_detail, name="egg_pos_supplier_detail"),
    path("egg-pos/purchases/", egg_pos.purchase_list, name="egg_pos_purchase_list"),
    path("egg-pos/purchases/add/", egg_pos.add_purchase, name="egg_pos_add_purchase"),
    path("egg-pos/purchases/<int:purchase_id>/edit/", egg_pos.edit_purchase, name="egg_pos_edit_purchase"),
    path("egg-pos/purchases/<int:purchase_id>/void/", egg_pos.void_purchase, name="egg_pos_void_purchase"),
    path("egg-pos/farm-transfer/", egg_pos.farm_transfer, name="egg_pos_farm_transfer"),
    path("egg-pos/farm-transfer/<int:transfer_id>/", egg_pos.farm_transfer_detail, name="egg_pos_farm_transfer_detail"),
    path("egg-pos/farm-transfer/<int:transfer_id>/edit/", egg_pos.edit_farm_transfer, name="egg_pos_edit_farm_transfer"),
    path("egg-pos/farm-transfer/<int:transfer_id>/void/", egg_pos.void_farm_transfer, name="egg_pos_void_farm_transfer"),
    path("egg-pos/farm-transfer/<int:transfer_id>/payment/", egg_pos.record_farm_transfer_payment, name="egg_pos_record_farm_transfer_payment"),
    path("egg-pos/sales/", egg_pos.sales, name="egg_pos_sales"),
    path("egg-pos/sku-report/", egg_pos_sku_report.sku_report, name="egg_pos_sku_report"),
    path("egg-pos/customers/", egg_pos.customers, name="egg_pos_customers"),
    path("egg-pos/customers/add/", egg_pos.add_customer, name="egg_pos_add_customer"),
    path("egg-pos/customers/<int:customer_id>/", egg_pos.customer_detail, name="egg_pos_customer_detail"),
    path("egg-pos/sales/new/", egg_pos.new_sale, name="egg_pos_new_sale"),
    path("egg-pos/sales/<int:sale_id>/", egg_pos.sale_detail, name="egg_pos_sale_detail"),
    path("egg-pos/sales/<int:sale_id>/invoice/", egg_pos.sale_invoice, name="egg_pos_sale_invoice"),
    path("egg-pos/sales/<int:sale_id>/payment/", egg_pos.record_sale_payment, name="egg_pos_record_sale_payment"),
    path("egg-pos/sales/<int:sale_id>/reverse/", egg_pos.reverse_pos_sale, name="egg_pos_reverse_sale"),
    path("egg-pos/sales/<int:sale_id>/edit/", egg_pos.edit_pos_sale, name="egg_pos_edit_sale"),
    path("egg-pos/sales/<int:sale_id>/restore/", egg_pos.undo_pos_sale_reversal, name="egg_pos_restore_sale"),
    path("egg-pos/staff-access/", egg_pos.staff_access, name="egg_pos_staff_access"),
    path("egg-pos/admin-expenses/", egg_pos_admin_expenses.admin_expenses, name="egg_pos_admin_expenses"),
    path("egg-pos/admin-loans/", egg_pos_admin_loans.admin_loans, name="egg_pos_admin_loans"),
    path("egg-pos/admin-expenses/<int:expense_id>/void/", egg_pos_admin_expenses.void_admin_expense, name="egg_pos_void_admin_expense"),
    path("egg-pos/admin-expenses/<int:expense_id>/correct/", egg_pos_admin_expense_correction.correct_admin_expense, name="egg_pos_correct_admin_expense"),
    path("egg-pos/expenses/", egg_pos.expenses, name="egg_pos_expenses"),
    path("egg-pos/expenses/<int:expense_id>/approve/", egg_pos.approve_expense, name="egg_pos_approve_expense"),
    path("egg-pos/cash-settlements/", egg_pos.cash_settlements, name="egg_pos_cash_settlements"),
    path("egg-pos/commissions/", egg_pos.commissions, name="egg_pos_commissions"),
    path("egg-pos/accounts/", egg_pos.accounting_overview, name="egg_pos_accounting"),
    path("egg-pos/accounts/transfer-funds/", egg_pos.transfer_funds, name="egg_pos_transfer_funds"),
    path("egg-pos/accounts/owner-capital/", egg_pos.owner_capital, name="egg_pos_owner_capital"),
    path("egg-pos/accounts/general-ledger/", egg_pos.general_ledger, name="egg_pos_general_ledger"),
    path("egg-pos/accounts/cashbook/", egg_pos.cashbook, name="egg_pos_cashbook"),
    path("egg-pos/accounts/trial-balance/", egg_pos.trial_balance, name="egg_pos_trial_balance"),
    path("egg-pos/accounts/income-statement/", egg_pos.income_statement, name="egg_pos_income_statement"),
    path("egg-pos/accounts/ledger/<str:party_type>/<int:party_id>/", egg_pos.party_ledger, name="egg_pos_party_ledger"),
    path("goats/", goats.goat_dashboard, name="goat_dashboard"),
    path("goats/add/", goats.add_goat, name="add_goat"),
    path("goats/<int:goat_id>/", goats.goat_detail, name="goat_detail"),
    path("goats/<int:goat_id>/weight/add/", goats.add_goat_weight, name="add_goat_weight"),
    path("goats/<int:goat_id>/pedigree/", goats.edit_goat_pedigree, name="edit_goat_pedigree"),
    path("goats/<int:goat_id>/dates/", goat_age.edit_goat_dates, name="edit_goat_dates"),
    path("goats/breeding/", goats.goat_breeding, name="goat_breeding"),
    path("goats/breeding/compatibility/", goats.goat_breeding_compatibility, name="goat_breeding_compatibility"),
    path("goats/breeding/<int:breeding_id>/status/", goats.update_goat_breeding_status, name="update_goat_breeding_status"),
    path("goats/breeding/<int:breeding_id>/kidding/", goats.record_goat_kidding, name="record_goat_kidding"),
    path("goats/costs/", goats.goat_costs, name="goat_costs"),
    path("goats/costs/add/<str:category>/", goats.add_goat_cost, name="add_goat_cost"),
    path("goats/finance/", goats.goat_finance, name="goat_finance"),
    path("goats/<int:goat_id>/sale/", goats.add_goat_sale, name="add_goat_sale"),
    path("goat-accounts/", goats.goat_accounts, name="goat_accounts"),
    path("goat-accounts/<int:owner_id>/", goats.goat_account_detail, name="goat_account_detail"),
    path("goat-accounts/<int:owner_id>/payment/", goats.record_goat_account_payment, name="record_goat_account_payment"),
    path("goats/<int:goat_id>/photo/", goats.goat_photo, name="goat_photo"),
    path("goats/<int:goat_id>/photo/update/", goats.update_goat_photo, name="update_goat_photo"),
    path("finance-tracker/", finance_tracker.finance_tracker, name="finance_tracker"),
    path("investor-accounts/", investor_accounts.investor_accounts, name="investor_accounts"),
    path("investor-accounts/<int:allocation_id>/", investor_accounts.investor_account_detail, name="investor_account_detail"),
    path("investor-accounts/<int:allocation_id>/payment/", investor_accounts.record_investor_account_payment, name="record_investor_account_payment"),
    path("investor-accounts/<int:allocation_id>/sale-payout/", investor_accounts.record_investor_sale_payout, name="record_investor_sale_payout"),
    path("investor-accounts/farm/<int:batch_id>/", investor_accounts.farm_account_detail, name="farm_account_detail"),
    path("investor-accounts/farm/<int:batch_id>/contribution/", investor_accounts.record_farm_account_payment, name="record_farm_account_payment"),
    path("investor-accounts/farm/<int:batch_id>/sale-withdrawal/", investor_accounts.record_farm_sale_withdrawal, name="record_farm_sale_withdrawal"),
    path("add-sale/", finance_tracker.add_sale_record, name="add_sale_record"),
    path("finance-tracker/batch/<int:batch_id>/all-birds-sold/", finance_tracker.mark_all_birds_sold, name="mark_all_birds_sold"),
    path("finance-tracker/batch/<int:batch_id>/undo-all-birds-sold/", finance_tracker.undo_all_birds_sold, name="undo_all_birds_sold"),
    path("feed-list/", finance_tracker.feed_list, name="feed_list"),
    path("add-feed/", finance_tracker.add_feed_entry, name="add_feed_entry"),
    path("medicine-list/", finance_tracker.medicine_list, name="medicine_list"),
    path("add-medicine/",finance_tracker.add_medicine_entry, name="add_medicine_entry"),
    path("expenses/", sales.expense_list, name="expense_list"),
    path("add-expense/",sales.add_expense,name="add_expense"),
    path("add-chick-cost/", finance_tracker.add_chick_cost, name="add_chick_cost"),
    path("batch-report/pdf/<int:batch_id>/investor/<int:allocation_id>/", finance_tracker.batch_report_pdf_investor,name="batch_report_pdf_investor"),
    path("batch-report/", finance_tracker.batch_report, name="batch_report"),
    path("dashboard-v2/", sensor.dashboard_v2, name="dashboard_v2"),
    path("logout/", sensor.logout_user, name="logout"),
    path("user-activity/", sensor.user_activity, name="user_activity"),



]
# Public Lahore-only egg store; retail accounts are independent from staff login.
from api.views import online_shop, online_password_reset, online_promotion_dashboard, website_analytics, customer_accounts, meta_catalogue
urlpatterns += [
    path('shop/', online_shop.storefront, name='raynoor_store'),
    path('shop/meta-catalogue.csv', meta_catalogue.product_feed, name='raynoor_meta_catalogue'),
    path('shop/product/<int:offer_id>/', online_shop.product_detail, name='raynoor_product_detail'),
    path('shop/prebook/<int:offer_id>/', online_shop.online_prebooking, name='raynoor_online_prebooking'),
    path('shop/photos/<int:offer_id>/', online_shop.offer_photo, name='raynoor_offer_photo'),
    path('shop/gallery/<int:photo_id>/', online_shop.offer_gallery_photo, name='raynoor_offer_gallery_photo'),
    path('shop/cart/', online_shop.cart, name='raynoor_cart'),
    path('shop/cart/update/', online_shop.cart_change, name='raynoor_cart_update'),
    path('shop/checkout/', online_shop.checkout, name='raynoor_checkout'),
    path('shop/booking/<uuid:token>/', online_shop.combined_prebooking_receipt, name='raynoor_combined_prebooking_receipt'),
    path('shop/track/', online_shop.lookup_order_status, name='raynoor_order_lookup'),
    path('shop/order-confirmed/', online_shop.meta_receipt, name='raynoor_meta_receipt'),
    path('shop/order/<str:token>/', online_shop.tracking, name='raynoor_order_tracking'),
    path('shop/order/<str:token>/invoice/', online_shop.order_document, name='raynoor_order_document'),
    path('shop/google/start/', customer_accounts.google_start, name='raynoor_google_start'),
    path('shop/google/callback/', customer_accounts.google_callback, name='raynoor_google_callback'),
    path('shop/google/complete/', customer_accounts.google_complete, name='raynoor_google_complete'),
    path('shop/my-account/profile/', customer_accounts.account_profile, name='raynoor_profile'),
    path('shop/verify-email/<str:token>/', customer_accounts.verify_email, name='raynoor_verify_email'),
    path('shop/email-recovery/', customer_accounts.email_reset_request, name='raynoor_email_forgot'),
    path('shop/email-reset/<str:token>/', customer_accounts.email_reset, name='raynoor_email_reset'),
    path('shop/my-account/invoice/<int:sale_id>/', customer_accounts.account_invoice, name='raynoor_account_invoice'),
    path('shop/my-account/reorder/<int:order_id>/', customer_accounts.reorder, name='raynoor_reorder'),
    path('egg-pos/customer-invoice-access/', customer_accounts.approve_invoice, name='raynoor_invoice_access_admin'),
    path('shop/sign-in/', online_shop.retail_login, name='raynoor_retail_login'),
    path('shop/forgot-password/', online_password_reset.request_reset, name='raynoor_retail_forgot_password'),
    path('shop/reset-password/<int:reset_id>/<str:token>/', online_password_reset.reset_password, name='raynoor_retail_reset_password'),
    path('egg-pos/customer-password-resets/', online_password_reset.admin_requests, name='raynoor_admin_customer_resets'),
    path('shop/register/', online_shop.retail_register, name='raynoor_retail_register'),
    path('shop/sign-out/', online_shop.retail_logout, name='raynoor_retail_logout'),
    path('shop/my-orders/', online_shop.account_orders, name='raynoor_account'),
    path('egg-pos/website-analytics/', website_analytics.dashboard, name='raynoor_analytics'),
    path('egg-pos/promotions/', online_promotion_dashboard.dashboard, name='raynoor_promotions'),
    path('egg-pos/online-orders/shop-setup/', online_shop.shop_setup, name='raynoor_shop_setup'),
    path('egg-pos/online-orders/', online_shop.admin_orders, name='raynoor_admin_orders'),
    path('egg-pos/online-orders/<int:order_id>/', online_shop.admin_order_detail, name='raynoor_admin_order_detail'),
    path('egg-pos/online-orders/<int:order_id>/action/', online_shop.admin_order_action, name='raynoor_admin_order_action'),
]

# RAYNOOR_PURCHASE_SKU_TRANSFER_V1
from api.views import egg_pos_sku_transfer
urlpatterns += [
    path("egg-pos/purchases/<int:purchase_id>/sku-transfer/", egg_pos_sku_transfer.purchase_sku_transfer, name="egg_pos_sku_transfer"),
    path("egg-pos/purchases/<int:purchase_id>/sku-transfer/<int:transfer_id>/reverse/", egg_pos_sku_transfer.reverse_purchase_sku_transfer, name="egg_pos_reverse_sku_transfer"),
]

# RayNoor Packing & Materials Inventory
from api.views import retail_packaging
urlpatterns += [path('egg-pos/packing/', retail_packaging.packing_dashboard, name='egg_pos_packing')]
