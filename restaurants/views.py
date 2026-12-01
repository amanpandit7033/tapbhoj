import io
import qrcode
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from core.decorators import owner_required, role_required, strict_owner_required
from .forms import RestaurantProfileForm


@owner_required
def dashboard_home(request):
    """Owner/Manager dashboard home screen with status, quick stats, and primary actions."""
    if request.staff_role not in ('owner', 'manager'):
        return redirect('dashboard:orders')
    from django.utils import timezone
    from django.db.models import Sum, Q

    restaurant = request.restaurant
    categories = restaurant.categories.all()
    items = restaurant.menu_items.all()

    total_categories = categories.count()
    total_items = items.count()
    sold_out_items = items.filter(is_available=False).count()

    # Today's Orders & Sales
    today_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_orders = restaurant.orders.filter(created_at__gte=today_start)
    today_orders_count = today_orders.count()
    today_sales = today_orders.filter(~Q(status='cancelled')).aggregate(s=Sum('total_amount'))['s'] or 0
    recent_orders = restaurant.orders.all().order_by('-created_at')[:5]

    context = {
        'restaurant': restaurant,
        'total_categories': total_categories,
        'total_items': total_items,
        'sold_out_items': sold_out_items,
        'number_of_tables': restaurant.number_of_tables,
        'today_orders_count': today_orders_count,
        'today_sales': today_sales,
        'recent_orders': recent_orders,
    }
    return render(request, 'dashboard/home.html', context)


@strict_owner_required
def dashboard_profile(request):
    """Edit restaurant profile: name, logo, WhatsApp number, review link, etc."""
    restaurant = request.restaurant

    if request.method == 'POST':
        form = RestaurantProfileForm(request.POST, request.FILES, instance=restaurant)
        if form.is_valid():
            rest = form.save(commit=False)
            rest.boundary_polygon = []  # Clear complex polygon
            rest.save()
            messages.success(request, 'Restaurant profile updated successfully.')
            return redirect('dashboard:profile')
    else:
        form = RestaurantProfileForm(instance=restaurant)

    return render(request, 'dashboard/profile.html', {
        'restaurant': restaurant,
        'form': form,
    })


@strict_owner_required
def dashboard_toggle_status(request):
    """Toggle restaurant status between active and paused with one tap."""
    if request.method == 'POST':
        restaurant = request.restaurant
        if restaurant.status == 'active':
            restaurant.status = 'paused'
            messages.info(request, 'Restaurant menu is now temporarily paused for customers.')
        else:
            restaurant.status = 'active'
            messages.success(request, 'Restaurant menu is now active and accepting orders!')
        restaurant.save()
    return redirect('dashboard:home')


@role_required('owner', 'manager', 'waiter')
def dashboard_tables(request):
    """View and download QR codes and links for each table, with live seated diner presence."""
    restaurant = request.restaurant
    base_url = request.build_absolute_uri(reverse('public:menu', kwargs={'slug': restaurant.slug}))
    
    from orders.models import TableSession
    from public.consumers import get_table_diners
    from restaurants.utils import encode_table_token

    active_sessions = {
        str(s.table_number): s
        for s in TableSession.objects.filter(restaurant=restaurant, is_active=True)
    }

    tables = []
    occupied_tables_count = 0
    total_active_diners = 0

    for num in range(1, restaurant.number_of_tables + 1):
        t_num = str(num)
        token = encode_table_token(restaurant, t_num)
        table_url = f"{base_url}?t={token}"
        session = active_sessions.get(t_num)

        live_diners = get_table_diners(restaurant.slug, t_num)
        if not live_diners and session:
            live_diners = session.active_diners or []

        diners_count = len(live_diners)
        if diners_count > 0:
            occupied_tables_count += 1
            total_active_diners += diners_count

        tables.append({
            'number': num,
            'url': table_url,
            'is_active': bool(session or diners_count > 0),
            'diners': live_diners,
            'diners_count': diners_count,
        })

    return render(request, 'dashboard/tables.html', {
        'restaurant': restaurant,
        'tables': tables,
        'base_url': base_url,
        'occupied_tables_count': occupied_tables_count,
        'total_active_diners': total_active_diners,
    })


@role_required('owner', 'manager', 'waiter')
def table_qr_code(request, table_number):
    """Generate and stream a high-resolution PNG QR code for a specific table."""
    from restaurants.utils import encode_table_token
    restaurant = request.restaurant
    base_url = request.build_absolute_uri(reverse('public:menu', kwargs={'slug': restaurant.slug}))
    token = encode_table_token(restaurant, table_number)
    table_url = f"{base_url}?t={token}"

    # Generate QR Code image
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(table_url)
    qr.make(fit=True)

    img = qr.make_image(fill_color="#123D33", back_color="#FFFFFF")

    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)

    filename = f"{restaurant.slug}-table-{table_number}-qr.png"
    response = HttpResponse(buffer.getvalue(), content_type='image/png')
    response['Content-Disposition'] = f'inline; filename="{filename}"'
    return response


@role_required('owner', 'manager', 'waiter')
def table_print_sheet(request):
    """Printable sheet with table QR cards for table stands or sticker prints."""
    from restaurants.utils import encode_table_token
    restaurant = request.restaurant
    base_url = request.build_absolute_uri(reverse('public:menu', kwargs={'slug': restaurant.slug}))
    
    tables = []
    for num in range(1, restaurant.number_of_tables + 1):
        token = encode_table_token(restaurant, num)
        tables.append({
            'number': num,
            'url': f"{base_url}?t={token}",
            'qr_url': reverse('dashboard:table_qr', kwargs={'table_number': num}),
        })

    return render(request, 'dashboard/tables_print.html', {
        'restaurant': restaurant,
        'tables': tables,
    })


@strict_owner_required
def owner_password_change(request):
    """Allow logged-in restaurant owner to change their account password securely."""
    restaurant = request.restaurant

    if request.method == 'POST':
        form = PasswordChangeForm(user=request.user, data=request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)
            messages.success(request, 'Your password was changed successfully!')
            return redirect('dashboard:profile')
    else:
        form = PasswordChangeForm(user=request.user)

    for field in form.fields.values():
        field.widget.attrs.update({
            'class': 'w-full text-xs rounded-xl px-3.5 py-2.5 bg-white border border-slate-200 text-slate-900 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-primary-600 transition-all shadow-xs'
        })

    return render(request, 'dashboard/password_change.html', {
        'restaurant': restaurant,
        'form': form,
    })


@strict_owner_required
def dashboard_staff(request):
    """List and add restaurant staff members (Managers, Cashiers, Waiters, Kitchen)."""
    from django.contrib.auth.models import User
    from django.shortcuts import get_object_or_404
    from accounts.models import StaffMember

    restaurant = request.restaurant

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        role = request.POST.get('role', 'waiter').strip()
        phone = request.POST.get('phone', '').strip()
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '').strip()

        valid_roles = {c[0] for c in StaffMember.ROLE_CHOICES}
        if role not in valid_roles:
            role = 'waiter'

        if not name:
            messages.error(request, 'Staff name is required.')
            return redirect('dashboard:staff')

        linked_user = None
        if username or password:
            if not username or not password:
                messages.error(request, 'Both username and password are required to create a login account.')
                return redirect('dashboard:staff')
            if User.objects.filter(username__iexact=username).exists():
                messages.error(request, f'Username "{username}" is already taken. Please choose another.')
                return redirect('dashboard:staff')
            linked_user = User.objects.create_user(
                username=username,
                password=password,
                first_name=name[:30],
                is_staff=False,
            )

        StaffMember.objects.create(
            restaurant=restaurant,
            user=linked_user,
            name=name,
            role=role,
            phone=phone,
            is_active=True,
        )
        messages.success(request, f'Staff member "{name}" added successfully.')
        return redirect('dashboard:staff')

    staff_list = StaffMember.objects.filter(restaurant=restaurant).select_related('user')
    active_count = staff_list.filter(is_active=True).count()

    return render(request, 'dashboard/staff.html', {
        'restaurant': restaurant,
        'staff_list': staff_list,
        'active_count': active_count,
        'role_choices': StaffMember.ROLE_CHOICES,
    })


@strict_owner_required
def staff_toggle_active(request, pk):
    """Activate or deactivate a staff member (and their login account if linked)."""
    if request.method == 'POST':
        from django.shortcuts import get_object_or_404
        from accounts.models import StaffMember
        staff = get_object_or_404(StaffMember, pk=pk, restaurant=request.restaurant)
        staff.is_active = not staff.is_active
        staff.save(update_fields=['is_active'])
        if staff.user:
            staff.user.is_active = staff.is_active
            staff.user.save(update_fields=['is_active'])
        state = 'activated' if staff.is_active else 'deactivated'
        messages.success(request, f'{staff.name} has been {state}.')
    return redirect('dashboard:staff')


@strict_owner_required
def staff_delete(request, pk):
    """Remove a staff member and their dedicated staff login user if applicable."""
    if request.method == 'POST':
        from django.shortcuts import get_object_or_404
        from accounts.models import StaffMember
        staff = get_object_or_404(StaffMember, pk=pk, restaurant=request.restaurant)
        staff_name = staff.name
        linked_user = staff.user
        staff.delete()
        if linked_user and not hasattr(linked_user, 'owner_profile') and not linked_user.is_superuser:
            linked_user.delete()
        messages.success(request, f'Staff member "{staff_name}" removed.')
    return redirect('dashboard:staff')


@role_required('owner', 'manager', 'cashier', 'waiter')
def dashboard_wallet(request):
    """Waiter Tip Wallet: shows tip balances and ledger (waiter sees own; owner/manager/cashier see all)."""
    from django.db.models import Sum
    from accounts.models import StaffMember, WaiterWalletTransaction

    restaurant = request.restaurant
    is_waiter_view = (request.staff_role == 'waiter')

    if is_waiter_view:
        waiters = StaffMember.objects.filter(pk=request.user.staff_profile.pk)
        transactions = WaiterWalletTransaction.objects.filter(
            restaurant=restaurant, staff=request.user.staff_profile
        ).select_related('staff', 'order')[:40]
    else:
        waiters = StaffMember.objects.filter(restaurant=restaurant, role='waiter').order_by('-wallet_balance', 'name')
        transactions = WaiterWalletTransaction.objects.filter(
            restaurant=restaurant
        ).select_related('staff', 'order')[:40]

    total_unsettled = waiters.aggregate(total=Sum('wallet_balance'))['total'] or 0

    return render(request, 'dashboard/wallet.html', {
        'restaurant': restaurant,
        'waiters': waiters,
        'transactions': transactions,
        'total_unsettled': total_unsettled,
        'is_waiter_view': is_waiter_view,
    })


@role_required('owner', 'manager', 'cashier')
def wallet_payout(request, staff_id):
    """Settle a waiter's accumulated tip wallet balance (cash/UPI payout)."""
    if request.method == 'POST':
        from decimal import Decimal
        from django.db import transaction
        from django.db.models import F
        from accounts.models import StaffMember, WaiterWalletTransaction

        staff = get_object_or_404(StaffMember, pk=staff_id, restaurant=request.restaurant, role='waiter')
        with transaction.atomic():
            staff_locked = StaffMember.objects.select_for_update().get(pk=staff.pk)
            if staff_locked.wallet_balance > 0:
                payout_amount = Decimal(str(staff_locked.wallet_balance))
                StaffMember.objects.filter(pk=staff_locked.pk).update(wallet_balance=F('wallet_balance') - payout_amount)
                WaiterWalletTransaction.objects.create(
                    restaurant=request.restaurant,
                    staff=staff_locked,
                    tx_type='payout',
                    amount=payout_amount,
                    note=f"Settled by {request.user.username}",
                    created_by=request.user,
                )
                messages.success(request, f'Settled ₹{payout_amount:.0f} tip payout for {staff_locked.name}.')
            else:
                messages.info(request, f'{staff_locked.name} has ₹0 balance to settle.')
    return redirect('dashboard:wallet')


@role_required('owner', 'manager')
def dashboard_expenses(request):
    """Store Expense Tracker: record, filter, and monitor operational expenses."""
    from django.core.paginator import Paginator
    from django.db.models import Q, Sum
    from django.utils import timezone
    from .forms import ExpenseForm
    from .models import Expense

    restaurant = request.restaurant

    if request.method == 'POST':
        form = ExpenseForm(request.POST)
        if form.is_valid():
            expense = form.save(commit=False)
            expense.restaurant = restaurant
            expense.recorded_by = request.user.username
            expense.save()
            messages.success(request, f'Recorded expense "{expense.title}" (₹{expense.amount:.0f}).')
            return redirect('dashboard:expenses')
        else:
            messages.error(request, 'Please check the expense details and try again.')
    else:
        form = ExpenseForm()

    today = timezone.localdate()
    month_start = today.replace(day=1)

    search_query = request.GET.get('q', '').strip()
    from_date = request.GET.get('from_date', '').strip()
    to_date = request.GET.get('to_date', '').strip()
    category_filter = request.GET.get('category', '').strip()

    base_qs = Expense.objects.filter(restaurant=restaurant)
    today_expenses = base_qs.filter(expense_date=today).aggregate(s=Sum('amount'))['s'] or 0
    month_expenses = base_qs.filter(expense_date__gte=month_start).aggregate(s=Sum('amount'))['s'] or 0
    total_expenses = base_qs.aggregate(s=Sum('amount'))['s'] or 0
    total_entries = base_qs.count()

    filtered_qs = base_qs
    if search_query:
        filtered_qs = filtered_qs.filter(Q(title__icontains=search_query) | Q(notes__icontains=search_query))
    if category_filter:
        filtered_qs = filtered_qs.filter(category=category_filter)
    if from_date:
        filtered_qs = filtered_qs.filter(expense_date__gte=from_date)
    if to_date:
        filtered_qs = filtered_qs.filter(expense_date__lte=to_date)

    filtered_total = filtered_qs.aggregate(s=Sum('amount'))['s'] or 0
    paginator = Paginator(filtered_qs, 10)
    page_obj = paginator.get_page(request.GET.get('page'))

    return render(request, 'dashboard/expenses.html', {
        'restaurant': restaurant,
        'form': form,
        'expenses': page_obj,
        'page_obj': page_obj,
        'today_expenses': today_expenses,
        'month_expenses': month_expenses,
        'total_expenses': total_expenses,
        'total_entries': total_entries,
        'filtered_total': filtered_total,
        'search_query': search_query,
        'from_date': from_date,
        'to_date': to_date,
        'category_filter': category_filter,
        'category_choices': Expense.CATEGORY_CHOICES,
    })


@role_required('owner', 'manager')
def expense_delete(request, pk):
    """Delete an expense entry belonging to the current restaurant."""
    if request.method == 'POST':
        from .models import Expense
        expense = get_object_or_404(Expense, pk=pk, restaurant=request.restaurant)
        title = expense.title
        expense.delete()
        messages.success(request, f'Expense "{title}" deleted.')
    return redirect('dashboard:expenses')
