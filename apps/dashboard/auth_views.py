"""Staff sign-in for the dashboard: its own pages instead of the Django admin ones."""
import re

from django import forms
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm
from django.core.cache import cache
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.translation import get_language
from django.views import View

MAX_FAILURES = 5
LOCK_SECONDS = 15 * 60

TEXT = {
    'ar': {
        'title': 'تسجيل الدخول',
        'subtitle': 'لوحة الإدارة لفريق العمل',
        'phone': 'رقم الموبايل',
        'phone_hint': 'زي 0790000000 أو ‎+962790000000',
        'password': 'كلمة المرور',
        'show': 'إظهار',
        'hide': 'إخفاء',
        'submit': 'دخول',
        'loading': 'جاري الدخول…',
        'forgot': 'نسيت كلمة المرور؟ كلّم مدير النظام يعملك واحدة جديدة.',
        'panel_title': 'إدارة RootsExams',
        'panel_text': 'بنك الأسئلة والباقات والاشتراكات والمدفوعات في مكان واحد، وكل واحد بيشوف شغله بس.',
        'roles': ['المدير: كل حاجة', 'المحاسب: المدفوعات والاشتراكات', 'إدخال البيانات: الأسئلة والتصنيفات'],
        'back': 'الرجوع للموقع',
        'invalid': 'رقم الموبايل أو كلمة المرور غلط.',
        'not_staff': 'الحساب ده مش من فريق العمل، فمش مسموح له يدخل لوحة الإدارة.',
        'inactive': 'الحساب ده موقوف.',
        'locked': 'محاولات كتير غلط. استنى ربع ساعة وجرّب تاني.',
        'pw_title': 'تغيير كلمة المرور',
        'pw_old': 'كلمة المرور الحالية',
        'pw_new': 'كلمة المرور الجديدة',
        'pw_new2': 'أكّد كلمة المرور الجديدة',
        'pw_rules': '8 حروف على الأقل، ومتبقاش أرقام بس، ومتبقاش شبه رقم موبايلك.',
        'pw_save': 'حفظ كلمة المرور',
        'pw_done': 'اتغيّرت كلمة المرور.',
    },
    'en': {
        'title': 'Sign in',
        'subtitle': 'Staff dashboard',
        'phone': 'Mobile number',
        'phone_hint': 'e.g. 0790000000 or +962790000000',
        'password': 'Password',
        'show': 'Show',
        'hide': 'Hide',
        'submit': 'Sign in',
        'loading': 'Signing in…',
        'forgot': 'Forgot your password? Ask the system admin for a new one.',
        'panel_title': 'RootsExams admin',
        'panel_text': 'Question bank, packages, subscriptions and payments in one place, each role sees only its own work.',
        'roles': ['Admin: everything', 'Accountant: payments and subscriptions', 'Data entry: questions and categories'],
        'back': 'Back to the website',
        'invalid': 'Wrong mobile number or password.',
        'not_staff': 'This account is not a staff account, so it cannot open the dashboard.',
        'inactive': 'This account is disabled.',
        'locked': 'Too many wrong attempts. Wait 15 minutes and try again.',
        'pw_title': 'Change password',
        'pw_old': 'Current password',
        'pw_new': 'New password',
        'pw_new2': 'Confirm new password',
        'pw_rules': 'At least 8 characters, not only digits, not close to your mobile number.',
        'pw_save': 'Save password',
        'pw_done': 'Your password was changed.',
    },
}


def texts():
    return TEXT['en'] if (get_language() or 'ar').startswith('en') else TEXT['ar']


def normalize_phone(value):
    """Accept the local ways people type a Jordanian mobile number; anything else is left as typed."""
    raw = (value or '').strip()
    digits = re.sub(r'[\s\-()]', '', raw)
    if re.fullmatch(r'0?7\d{8}', digits):
        return '+962' + digits[-9:]
    if re.fullmatch(r'(00)?9627\d{8}', digits):
        return '+962' + digits[-9:]
    return digits if digits.startswith('+') else raw


def is_staff(user):
    return user.is_active and (user.is_staff or user.is_admin())


class StaffLoginForm(AuthenticationForm):
    def __init__(self, request=None, *args, **kwargs):
        super().__init__(request, *args, **kwargs)
        t = texts()
        self.error_messages = {**self.error_messages, 'invalid_login': t['invalid'], 'inactive': t['inactive']}
        self.fields['username'].widget.attrs.update({'autocomplete': 'username', 'inputmode': 'tel', 'dir': 'ltr'})
        self.fields['password'].widget.attrs.update({'autocomplete': 'current-password'})

    def _lock_key(self):
        ip = (self.request.META.get('REMOTE_ADDR') or '') if self.request else ''
        return f"dashboard-login-failures:{ip}:{normalize_phone(self.data.get('username'))}"

    def clean(self):
        key = self._lock_key()
        if (cache.get(key) or 0) >= MAX_FAILURES:
            raise forms.ValidationError(texts()['locked'], code='locked')
        self.data = self.data.copy()
        self.data['username'] = normalize_phone(self.data.get('username'))
        self.cleaned_data['username'] = self.data['username']
        try:
            cleaned = super().clean()
        except forms.ValidationError:
            cache.set(key, (cache.get(key) or 0) + 1, LOCK_SECONDS)
            raise
        cache.delete(key)
        return cleaned

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not is_staff(user):
            raise forms.ValidationError(texts()['not_staff'], code='not_staff')


class DashboardLoginView(auth_views.LoginView):
    template_name = 'dashboard/auth/login.html'
    authentication_form = StaffLoginForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and is_staff(request.user):
            return redirect(self.get_success_url())
        return super().dispatch(request, *args, **kwargs)

    def get_default_redirect_url(self):
        return reverse('dashboard:index')

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), 't': texts()}


class DashboardLogoutView(View):
    """POST only (CSRF-safe); a plain visit just goes back to the dashboard."""

    def get(self, request):
        return redirect('dashboard:index')

    def post(self, request):
        logout(request)
        return redirect(f"{reverse('dashboard:login')}?next={reverse('dashboard:index')}")


class StaffPasswordChangeForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        t = texts()
        for name, label in (('old_password', 'pw_old'), ('new_password1', 'pw_new'), ('new_password2', 'pw_new2')):
            self.fields[name].label = t[label]
            self.fields[name].help_text = ''


class DashboardPasswordChangeView(auth_views.PasswordChangeView):
    template_name = 'dashboard/auth/password_change.html'
    form_class = StaffPasswordChangeForm
    success_url = reverse_lazy('dashboard:index')

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated or not is_staff(request.user):
            return redirect(f"{reverse('dashboard:login')}?next={request.path}")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, texts()['pw_done'])
        return response

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), 't': texts()}
