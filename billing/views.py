from collections import Counter, defaultdict
from datetime import timedelta
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import login as auth_login
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Avg, Count, Q, Sum
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from accounts.models import OwnerProfile
from core.decorators import strict_owner_required
from menu.models import MenuItem
from orders.models import OrderLog, TableSession
from restaurants.models import Restaurant
from .forms import (
    OwnerAccountEditForm,
    PlanForm,
    RestaurantEditForm,
    RestaurantOnboardForm,
    SubscriptionEditForm,
)
from .models import Plan, Subscription


# ==============================================================================
# Platform Admin Views (Restricted to Azmobia Staff)
# ==============================================================================

@staff_member_required(login_url='login')
def platform_dashboard(request):
    """
    Platform superadmin dashboard showing real-time today operational counts:
    orders, gross merchandise value, UPI verified revenue, active tables,
    store activity, and live order streams.
    """
    now = timezone.now()
    local_now = timezone.localtime(now)
    today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)

    # Today's orders
    today_orders_qs = OrderLog.objects.filter(created_at__gte=today_start).select_related('restaurant')
    today_order_count = today_orders_qs.count()
    today_volume = today_orders_qs.aggregate(total=Sum('total_amount'))['total'] or 0
    today_aov = (today_volume / today_order_count) if today_order_count > 0 else 0

    # Today's payment breakdown
    today_paid_orders = today_orders_qs.filter(payment_status='paid')
    today_paid_count = today_paid_orders.count()
    today_paid_volume = today_paid_orders.aggregate(total=Sum('total_amount'))['total'] or 0

    today_pending_payment_count = today_orders_qs.filter(payment_status='pending').count()
    today_unpaid_count = today_orders_qs.filter(payment_status='unpaid').count()

    # Order status breakdown for today
    status_counts = {
        'sent': today_orders_qs.filter(status='sent').count(),
        'preparing': today_orders_qs.filter(status='preparing').count(),
        'completed': today_orders_qs.filter(status='completed').count(),
        'cancelled': today_orders_qs.filter(status='cancelled').count(),
    }

    # Real-time active tables across all stores
    active_tables_count = TableSession.objects.filter(is_active=True).count()

    # Store counts
    total_stores_count = Restaurant.objects.count()
    active_stores_count = Restaurant.objects.filter(status='active').count()

    # Stores receiving orders today
    stores_active_today_count = today_orders_qs.values('restaurant_id').distinct().count()

    # Stores onboarded today
    new_stores_today_count = Restaurant.objects.filter(created_at__gte=today_start).count()

    # Top performing restaurants today
    top_restaurants_today = (
        Restaurant.objects.filter(orders__created_at__gte=today_start)
        .annotate(
            today_orders=Count('orders', filter=Q(orders__created_at__gte=today_start), distinct=True),
            today_revenue=Sum('orders__total_amount', filter=Q(orders__created_at__gte=today_start))
        )
        .order_by('-today_orders', '-today_revenue')
        .distinct()[:5]
    )

    # Latest orders placed today (live feed)
    recent_orders_today = today_orders_qs.order_by('-created_at')[:15]

    context = {
        'today_date': local_now,
        'today_order_count': today_order_count,
        'today_volume': today_volume,
        'today_aov': today_aov,
        'today_paid_count': today_paid_count,
        'today_paid_volume': today_paid_volume,
        'today_pending_payment_count': today_pending_payment_count,
        'today_unpaid_count': today_unpaid_count,
        'status_counts': status_counts,
        'active_tables_count': active_tables_count,
        'total_stores_count': total_stores_count,
        'active_stores_count': active_stores_count,
        'stores_active_today_count': stores_active_today_count,
        'new_stores_today_count': new_stores_today_count,
        'top_restaurants_today': top_restaurants_today,
        'recent_orders_today': recent_orders_today,
    }
    return render(request, 'platform/dashboard.html', context)


# Alias for backward compatibility
platform_today_dashboard = platform_dashboard


@staff_member_required(login_url='login')
def platform_stores(request):
    """Platform admin overview of all restaurants, statuses, and subscriptions."""
    status_filter = request.GET.get('status', '').strip()
    search_query = request.GET.get('q', '').strip()

    restaurants = Restaurant.objects.all().select_related('subscription').prefetch_related('owners__user')

    if status_filter:
        restaurants = restaurants.filter(status=status_filter)

    if search_query:
        restaurants = restaurants.filter(
            Q(name__icontains=search_query) |
            Q(slug__icontains=search_query) |
            Q(whatsapp_number__icontains=search_query)
        )

    # Key Platform Stats
    total_count = Restaurant.objects.count()
    active_count = Restaurant.objects.filter(status='active').count()
    trial_count = Subscription.objects.filter(status='trialing').count()
    paused_count = Restaurant.objects.filter(status='paused').count()

    # Expiring soon (within next 7 days)
    seven_days_later = timezone.now() + timedelta(days=7)
    expiring_soon_count = Subscription.objects.filter(
        Q(status='trialing', trial_end__lte=seven_days_later, trial_end__gte=timezone.now()) |
        Q(status='active', current_period_end__lte=seven_days_later, current_period_end__gte=timezone.now())
    ).count()

    context = {
        'restaurants': restaurants,
        'total_count': total_count,
        'active_count': active_count,
        'trial_count': trial_count,
        'paused_count': paused_count,
        'expiring_soon_count': expiring_soon_count,
        'status_filter': status_filter,
        'search_query': search_query,
    }
    return render(request, 'platform/stores.html', context)


@staff_member_required(login_url='login')
def platform_restaurant_create(request):
    """
    Requirement A1: Create restaurant + owner account + trial subscription in 1 single step.
    Sends welcome credentials email to owner.
    """
    if request.method == 'POST':
        form = RestaurantOnboardForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                # 1. Create Restaurant
                restaurant = Restaurant.objects.create(
                    name=form.cleaned_data['restaurant_name'],
                    slug=form.cleaned_data['slug'],
                    whatsapp_number=form.cleaned_data['whatsapp_number'],
                    number_of_tables=form.cleaned_data['number_of_tables'],
                    address=form.cleaned_data['address'],
                    status='active'
                )

                # 2. Create Owner User
                user = User.objects.create_user(
                    username=form.cleaned_data['owner_username'],
                    email=form.cleaned_data['owner_email'],
                    password=form.cleaned_data['owner_password'],
                    is_staff=False
                )

                # 3. Create Owner Profile
                OwnerProfile.objects.create(
                    user=user,
                    restaurant=restaurant
                )

                # 4. Create Subscription with Trial
                subscription = Subscription.objects.create(
                    restaurant=restaurant,
                    plan=form.cleaned_data.get('initial_plan'),
                    status='trialing'
                )
                trial_days = form.cleaned_data.get('trial_days', 14)
                subscription.activate_trial(trial_days=trial_days)

                # 5. Send Welcome Email
                login_url = request.build_absolute_uri(reverse('login'))
                subject = f"Welcome to Azmobia - Your Digital Menu is Ready ({restaurant.name})"
                message = (
                    f"Hello,\n\n"
                    f"Your Azmobia restaurant account for '{restaurant.name}' has been created!\n\n"
                    f"Login Details:\n"
                    f"Dashboard URL: {login_url}\n"
                    f"Username: {user.username}\n"
                    f"Password: {form.cleaned_data['owner_password']}\n\n"
                    f"Public Menu URL: {request.build_absolute_uri(reverse('public:menu', kwargs={'slug': restaurant.slug}))}\n\n"
                    f"You have a {trial_days}-day free trial active until {subscription.trial_end.strftime('%d %b %Y')}.\n\n"
                    f"Welcome aboard!\nAzmobia Team"
                )
                try:
                    send_mail(
                        subject,
                        message,
                        settings.DEFAULT_FROM_EMAIL,
                        [user.email],
                        fail_silently=True
                    )
                except Exception:
                    pass

            messages.success(request, f'Restaurant "{restaurant.name}" and owner account "{user.username}" created successfully!')
            return redirect('platform:restaurant_detail', pk=restaurant.pk)
    else:
        form = RestaurantOnboardForm()

    return render(request, 'platform/restaurant_create.html', {'form': form})


@staff_member_required(login_url='login')
def platform_restaurant_detail(request, pk):
    """View and manage restaurant details, owner account, menu items, orders, and subscription."""
    restaurant = get_object_or_404(
        Restaurant.objects.select_related('subscription').prefetch_related('owners__user'),
        pk=pk
    )
    subscription, _ = Subscription.objects.get_or_create(restaurant=restaurant)
    owner_profile = restaurant.owners.first()
    owner_user = owner_profile.user if owner_profile else None

    tab = request.GET.get('tab', 'overview')

    restaurant_form = RestaurantEditForm(instance=restaurant)
    owner_form = OwnerAccountEditForm(initial={'email': owner_user.email}) if owner_user else None
    sub_form = SubscriptionEditForm(instance=subscription)

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'update_restaurant':
            restaurant_form = RestaurantEditForm(request.POST, instance=restaurant)
            if restaurant_form.is_valid():
                restaurant_form.save()
                messages.success(request, f'Restaurant profile for "{restaurant.name}" updated successfully.')
                return redirect(f"{reverse('platform:restaurant_detail', kwargs={'pk': restaurant.pk})}?tab=settings")

        elif action == 'update_owner' and owner_user:
            owner_form = OwnerAccountEditForm(request.POST)
            if owner_form.is_valid():
                owner_user.email = owner_form.cleaned_data['email']
                new_pw = owner_form.cleaned_data.get('new_password')
                if new_pw:
                    owner_user.set_password(new_pw)
                    messages.success(request, f'Password for owner "{owner_user.username}" reset successfully!')
                else:
                    messages.success(request, f'Owner account "{owner_user.username}" updated.')
                owner_user.save()
                return redirect(f"{reverse('platform:restaurant_detail', kwargs={'pk': restaurant.pk})}?tab=settings")

        elif action == 'update_subscription':
            sub_form = SubscriptionEditForm(request.POST, instance=subscription)
            if sub_form.is_valid():
                sub_form.save()
                messages.success(request, 'Subscription settings updated successfully.')
                return redirect(f"{reverse('platform:restaurant_detail', kwargs={'pk': restaurant.pk})}?tab=subscription")

    # Categories & items for menu tab
    categories = restaurant.categories.prefetch_related('items').all()
    total_items_count = sum(c.items.count() for c in categories)

    # Orders for orders tab
    orders = restaurant.orders.all()[:50]
    orders_count = restaurant.orders.count()
    orders_total = restaurant.orders.aggregate(s=Sum('total_amount'))['s'] or 0

    return render(request, 'platform/restaurant_detail.html', {
        'restaurant': restaurant,
        'subscription': subscription,
        'owner': owner_user,
        'restaurant_form': restaurant_form,
        'owner_form': owner_form,
        'form': sub_form,
        'sub_form': sub_form,
        'categories': categories,
        'total_items_count': total_items_count,
        'orders': orders,
        'orders_count': orders_count,
        'orders_total': orders_total,
        'active_tab': tab,
    })


@staff_member_required(login_url='login')
def platform_toggle_restaurant(request, pk):
    """Requirement A2: 1-click activate or pause restaurant from platform admin."""
    restaurant = get_object_or_404(Restaurant, pk=pk)
    if restaurant.status == 'active':
        restaurant.status = 'paused'
        messages.info(request, f'"{restaurant.name}" is now paused.')
    else:
        restaurant.status = 'active'
        messages.success(request, f'"{restaurant.name}" is now active.')
    restaurant.save()
    return redirect('platform:dashboard')


@staff_member_required(login_url='login')
def platform_restaurant_delete(request, pk):
    """Safely delete restaurant and associated non-staff owner."""
    restaurant = get_object_or_404(Restaurant, pk=pk)
    if request.method == 'POST':
        name = restaurant.name
        owner_users = [op.user for op in restaurant.owners.all() if not op.user.is_staff]
        with transaction.atomic():
            restaurant.delete()
            for u in owner_users:
                if not OwnerProfile.objects.filter(user=u).exists():
                    u.delete()
        messages.success(request, f'Restaurant "{name}" and its data have been permanently deleted.')
        return redirect('platform:dashboard')

    return render(request, 'platform/restaurant_confirm_delete.html', {'restaurant': restaurant})


@staff_member_required(login_url='login')
def platform_clear_test_orders(request, pk):
    """Purge test orders for a restaurant."""
    restaurant = get_object_or_404(Restaurant, pk=pk)
    if request.method == 'POST':
        count = restaurant.orders.count()
        restaurant.orders.all().delete()
        messages.success(request, f'Successfully purged {count} order record(s) for "{restaurant.name}".')
    return redirect(f"{reverse('platform:restaurant_detail', kwargs={'pk': restaurant.pk})}?tab=orders")


@staff_member_required(login_url='login')
def platform_item_toggle(request, pk):
    """1-click toggle menu item availability directly from platform admin."""
    item = get_object_or_404(MenuItem, pk=pk)
    item.is_available = not item.is_available
    item.save(update_fields=['is_available'])
    state = "available" if item.is_available else "sold out"
    messages.success(request, f'"{item.name}" marked as {state}.')
    return redirect(f"{reverse('platform:restaurant_detail', kwargs={'pk': item.restaurant.pk})}?tab=menu")


@staff_member_required(login_url='login')
def platform_impersonate(request, pk):
    """
    Requirement A6: Impersonate an owner to assist with their menu or store settings.
    Logs staff member in as the restaurant's owner user and records impersonator session metadata.
    """
    restaurant = get_object_or_404(Restaurant, pk=pk)
    owner_profile = restaurant.owners.first()
    if not owner_profile or not owner_profile.user:
        messages.error(request, f'No owner user account found for "{restaurant.name}".')
        return redirect('platform:restaurant_detail', pk=pk)

    original_admin_id = request.user.id
    owner_user = owner_profile.user
    auth_login(request, owner_user)

    # Persist impersonation state across the newly authenticated session
    request.session['impersonator_id'] = original_admin_id
    request.session['impersonated_restaurant_name'] = restaurant.name
    request.session['impersonated_restaurant_id'] = restaurant.pk

    messages.info(request, f'Impersonating "{owner_user.username}" for restaurant "{restaurant.name}". Use "Exit Impersonation" at any time to return to Platform Admin.')
    return redirect('dashboard:home')


def platform_exit_impersonate(request):
    """
    Exit impersonation mode and return back to Platform Admin account.
    """
    impersonator_id = request.session.get('impersonator_id')
    restaurant_id = request.session.get('impersonated_restaurant_id')

    if not impersonator_id:
        messages.error(request, 'No active impersonation session found.')
        return redirect('dashboard:home')

    admin_user = get_object_or_404(User, pk=impersonator_id, is_staff=True)
    auth_login(request, admin_user)

    # Clean up impersonation session keys
    request.session.pop('impersonator_id', None)
    request.session.pop('impersonated_restaurant_name', None)
    request.session.pop('impersonated_restaurant_id', None)

    messages.success(request, 'Exited impersonation mode. Returned to Platform Admin.')
    if restaurant_id:
        return redirect('platform:restaurant_detail', pk=restaurant_id)
    return redirect('platform:dashboard')


@staff_member_required(login_url='login')
def platform_live_orders(request):
    """Cross-store live orders feed across all restaurants."""
    restaurant_id = request.GET.get('restaurant', '').strip()
    status_filter = request.GET.get('status', '').strip()
    table_query = request.GET.get('table', '').strip()

    orders_qs = OrderLog.objects.select_related('restaurant').all()

    if restaurant_id:
        orders_qs = orders_qs.filter(restaurant_id=restaurant_id)
    if status_filter:
        orders_qs = orders_qs.filter(status=status_filter)
    if table_query:
        orders_qs = orders_qs.filter(table_number__icontains=table_query)

    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_orders_count = OrderLog.objects.filter(created_at__gte=today_start).count()
    today_gmv = OrderLog.objects.filter(created_at__gte=today_start).aggregate(s=Sum('total_amount'))['s'] or 0
    total_gmv = OrderLog.objects.aggregate(s=Sum('total_amount'))['s'] or 0
    total_orders_count = OrderLog.objects.count()

    from django.core.paginator import Paginator

    restaurants = Restaurant.objects.all().order_by('name')
    paginator = Paginator(orders_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    # Enrich current page's order items with MenuItem photos in a single batch query
    item_ids = {
        it.get('id')
        for o in page_obj.object_list
        for it in (o.items_json or [])
        if it.get('id')
    }
    photo_map = {}
    if item_ids:
        for mi in MenuItem.objects.filter(id__in=item_ids).only('id', 'photo'):
            if mi.photo:
                photo_map[mi.id] = mi.photo.url

    for o in page_obj.object_list:
        enriched = []
        total_qty = 0
        for it in (o.items_json or []):
            qty = int(it.get('quantity') or 1)
            total_qty += qty
            item_copy = dict(it)
            if not item_copy.get('photo'):
                item_copy['photo'] = photo_map.get(it.get('id'), '')
            enriched.append(item_copy)
        o.enriched_items = enriched
        o.items_count = total_qty
        o.items_script_id = f"plat-order-items-{o.id}"

    return render(request, 'platform/live_orders.html', {
        'orders': page_obj,
        'page_obj': page_obj,
        'restaurants': restaurants,
        'selected_restaurant': restaurant_id,
        'selected_status': status_filter,
        'table_query': table_query,
        'today_orders_count': today_orders_count,
        'today_gmv': today_gmv,
        'total_gmv': total_gmv,
        'total_orders_count': total_orders_count,
    })


@staff_member_required(login_url='login')
def platform_analytics(request):
    """Platform-wide analytics dashboard."""
    now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    seven_days_ago = now - timedelta(days=7)
    thirty_days_ago = now - timedelta(days=30)

    total_orders = OrderLog.objects.count()
    total_gmv = OrderLog.objects.aggregate(s=Sum('total_amount'))['s'] or 0

    today_orders = OrderLog.objects.filter(created_at__gte=today_start).count()
    today_gmv = OrderLog.objects.filter(created_at__gte=today_start).aggregate(s=Sum('total_amount'))['s'] or 0

    week_orders = OrderLog.objects.filter(created_at__gte=seven_days_ago).count()
    week_gmv = OrderLog.objects.filter(created_at__gte=seven_days_ago).aggregate(s=Sum('total_amount'))['s'] or 0

    aov = (total_gmv / total_orders) if total_orders > 0 else 0

    restaurant_stats = Restaurant.objects.annotate(
        order_count=Count('orders'),
        total_revenue=Sum('orders__total_amount')
    ).order_by('-total_revenue')

    dish_counter = Counter()
    dish_revenue = defaultdict(float)
    dish_veg = {}

    for o in OrderLog.objects.all():
        for item in (o.items_json or []):
            name = item.get('name')
            if name:
                qty = item.get('quantity', 1)
                price = float(item.get('price', 0))
                dish_counter[name] += qty
                dish_revenue[name] += qty * price
                dish_veg[name] = item.get('is_veg', True)

    top_dishes = []
    for name, qty in dish_counter.most_common(10):
        top_dishes.append({
            'name': name,
            'quantity': qty,
            'revenue': dish_revenue[name],
            'is_veg': dish_veg.get(name, True)
        })

    sub_stats = {
        'active': Subscription.objects.filter(status='active').count(),
        'trialing': Subscription.objects.filter(status='trialing').count(),
        'past_due': Subscription.objects.filter(status='past_due').count(),
        'cancelled': Subscription.objects.filter(status='cancelled').count(),
    }

    return render(request, 'platform/analytics.html', {
        'total_orders': total_orders,
        'total_gmv': total_gmv,
        'today_orders': today_orders,
        'today_gmv': today_gmv,
        'week_orders': week_orders,
        'week_gmv': week_gmv,
        'aov': aov,
        'restaurant_stats': restaurant_stats,
        'top_dishes': top_dishes,
        'sub_stats': sub_stats,
    })


@staff_member_required(login_url='login')
def platform_plans(request):
    """Platform-wide commercial subscription plans management."""
    plans = Plan.objects.all().order_by('price')
    return render(request, 'platform/plans.html', {
        'plans': plans,
    })


@staff_member_required(login_url='login')
def platform_subscriptions(request):
    """Platform-wide store subscriptions management with filters."""
    qs = Subscription.objects.select_related('restaurant', 'plan').order_by('-created_at')

    # Status counts before filtering
    total_count = qs.count()
    active_count = qs.filter(status='active').count()
    trialing_count = qs.filter(status='trialing').count()
    past_due_count = qs.filter(status__in=['past_due', 'expired', 'paused']).count()

    # Status filter
    status_filter = request.GET.get('status', '').strip()
    if status_filter:
        if status_filter == 'past_due':
            qs = qs.filter(status__in=['past_due', 'expired', 'paused'])
        else:
            qs = qs.filter(status=status_filter)

    # Search filter
    search_q = request.GET.get('q', '').strip()
    if search_q:
        qs = qs.filter(
            Q(restaurant__name__icontains=search_q) |
            Q(restaurant__slug__icontains=search_q)
        )

    return render(request, 'platform/subscriptions.html', {
        'subscriptions': qs,
        'total_count': total_count,
        'active_count': active_count,
        'trialing_count': trialing_count,
        'past_due_count': past_due_count,
        'current_status': status_filter,
        'search_query': search_q,
    })


@staff_member_required(login_url='login')
def platform_billing_overview(request):
    """Legacy alias redirecting to subscriptions view."""
    return redirect('platform:subscriptions')


@staff_member_required(login_url='login')
def platform_plan_create(request):
    """Create a new subscription pricing plan."""
    if request.method == 'POST':
        form = PlanForm(request.POST)
        if form.is_valid():
            plan = form.save()
            messages.success(request, f'Subscription plan "{plan.name}" created successfully!')
            return redirect('platform:billing_overview')
    else:
        form = PlanForm()

    return render(request, 'platform/plan_form.html', {
        'form': form,
        'title': 'Create Subscription Plan',
        'is_edit': False,
    })


@staff_member_required(login_url='login')
def platform_plan_edit(request, pk):
    """Edit an existing subscription pricing plan."""
    plan = get_object_or_404(Plan, pk=pk)
    if request.method == 'POST':
        form = PlanForm(request.POST, instance=plan)
        if form.is_valid():
            form.save()
            messages.success(request, f'Subscription plan "{plan.name}" updated successfully!')
            return redirect('platform:billing_overview')
    else:
        form = PlanForm(instance=plan)

    return render(request, 'platform/plan_form.html', {
        'form': form,
        'plan': plan,
        'title': f'Edit Plan: {plan.name}',
        'is_edit': True,
    })


@staff_member_required(login_url='login')
def platform_plan_toggle(request, pk):
    """Toggle plan active/inactive status."""
    if request.method == 'POST':
        plan = get_object_or_404(Plan, pk=pk)
        plan.is_active = not plan.is_active
        plan.save(update_fields=['is_active'])
        status_label = 'activated' if plan.is_active else 'deactivated'
        messages.success(request, f'Plan "{plan.name}" {status_label}.')
    return redirect('platform:billing_overview')



# ==============================================================================
# Owner Subscription & Renewal Views
# ==============================================================================

@strict_owner_required
def owner_subscription(request):
    """Owner subscription status and renewal screen in owner dashboard."""
    restaurant = request.restaurant
    subscription, _ = Subscription.objects.get_or_create(restaurant=restaurant)
    plans = Plan.objects.filter(is_active=True)

    return render(request, 'dashboard/subscription.html', {
        'restaurant': restaurant,
        'subscription': subscription,
        'plans': plans,
        'razorpay_key_id': settings.RAZORPAY_KEY_ID,
    })


@strict_owner_required
def owner_renew(request):
    """Simulate or execute plan renewal with Razorpay reference."""
    if request.method == 'POST':
        plan_id = request.POST.get('plan_id')
        plan = get_object_or_404(Plan, pk=plan_id, is_active=True)
        subscription, _ = Subscription.objects.get_or_create(restaurant=request.restaurant)

        payment_id = request.POST.get('razorpay_payment_id', f'pay_sim_{timezone.now().timestamp():.0f}')
        order_id = request.POST.get('razorpay_order_id', f'order_sim_{timezone.now().timestamp():.0f}')

        subscription.renew(plan=plan, payment_id=payment_id, order_id=order_id)
        messages.success(request, f'Subscription renewed successfully for {plan.name}! Your menu is active.')

    return redirect('dashboard:subscription')
