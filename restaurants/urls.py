from django.urls import path
from billing import views as billing_views
from menu import views as menu_views
from orders import views as orders_views
from . import views

app_name = 'dashboard'

urlpatterns = [
    # Dashboard Home & Profile
    path('', views.dashboard_home, name='home'),
    path('profile/', views.dashboard_profile, name='profile'),
    path('password-change/', views.owner_password_change, name='password_change'),
    path('password-reset/', views.owner_password_change, name='password_reset'),
    path('toggle-status/', views.dashboard_toggle_status, name='toggle_status'),
    path('tables/', views.dashboard_tables, name='tables'),
    path('tables/<int:table_number>/qr/', views.table_qr_code, name='table_qr'),
    path('tables/print/', views.table_print_sheet, name='table_print'),

    # Staff Management & Waiter Tip Wallet
    path('staff/', views.dashboard_staff, name='staff'),
    path('staff/<int:pk>/toggle/', views.staff_toggle_active, name='staff_toggle'),
    path('staff/<int:pk>/delete/', views.staff_delete, name='staff_delete'),
    path('wallet/', views.dashboard_wallet, name='wallet'),
    path('wallet/<int:staff_id>/payout/', views.wallet_payout, name='wallet_payout'),

    # Store Expenses
    path('expenses/', views.dashboard_expenses, name='expenses'),
    path('expenses/<int:pk>/delete/', views.expense_delete, name='expense_delete'),

    # Menu Manager
    path('menu/', menu_views.menu_manager, name='menu'),
    path('menu/category/add/', menu_views.category_create, name='category_create'),
    path('menu/category/<int:pk>/edit/', menu_views.category_edit, name='category_edit'),
    path('menu/category/<int:pk>/delete/', menu_views.category_delete, name='category_delete'),
    path('menu/item/add/', menu_views.item_create, name='item_create'),
    path('menu/item/<int:pk>/edit/', menu_views.item_edit, name='item_edit'),
    path('menu/item/<int:pk>/delete/', menu_views.item_delete, name='item_delete'),
    path('menu/item/<int:pk>/toggle/', menu_views.item_toggle_availability, name='item_toggle'),

    # Subscription & Billing
    path('subscription/', billing_views.owner_subscription, name='subscription'),
    path('subscription/renew/', billing_views.owner_renew, name='subscription_renew'),

    # Orders & Insights (Phase 4)
    path('orders/', orders_views.dashboard_orders, name='orders'),
    path('orders/<int:pk>/status/', orders_views.order_update_status, name='order_status'),
    path('orders/<int:pk>/payment-status/', orders_views.order_update_payment_status, name='order_payment_status'),
    path('orders/<int:pk>/request-payment/', orders_views.order_request_payment, name='order_request_payment'),
    path('tables/<str:table_number>/clear-session/', orders_views.table_clear_session, name='table_clear_session'),
]
