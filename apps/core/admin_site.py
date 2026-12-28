"""
Custom Django admin site with RootsExams branding and dashboard stats.
"""
from django.contrib.admin import AdminSite
from django.db.models import Count, Sum


class RootsExamsAdminSite(AdminSite):
    site_header = 'RootsExams Administration'
    site_title = 'RootsExams Admin'
    index_title = 'Dashboard'
    index_template = 'admin/dashboard.html'

    def has_permission(self, request):
        # The Django admin is a technical back office for the owner only; staff use the dashboard.
        return request.user.is_active and request.user.is_superuser

    def login(self, request, extra_context=None):
        """Sign-in happens on the dashboard's own page."""
        from django.shortcuts import redirect
        from django.urls import reverse
        from django.utils.http import url_has_allowed_host_and_scheme, urlencode

        target = request.GET.get('next') or reverse(f'{self.name}:index')
        if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
            target = '/admin/'
        return redirect(f"{reverse('dashboard:login')}?{urlencode({'next': target})}")

    def password_change(self, request, extra_context=None):
        from django.shortcuts import redirect
        return redirect('dashboard:password_change')

    def logout(self, request, extra_context=None):
        """Log out (POST only, for CSRF safety) and go straight back to the login form instead of
        Django's "Logged out" page. A plain visit to the logout address just returns to the dashboard."""
        from django.contrib.auth import logout as auth_logout
        from django.shortcuts import redirect
        from django.urls import reverse

        if request.method == 'POST':
            auth_logout(request)
            return redirect(f"{reverse('dashboard:login')}?next=/admin/")
        return redirect('/admin/')

    def each_context(self, request):
        context = super().each_context(request)
        context['stats'] = self._get_stats()
        return context

    def _get_stats(self):
        # Local imports to avoid circular imports during app startup
        from apps.users.models import User
        from apps.content.models import Category, Blog, Testimonial
        from apps.exams.models import Question, ExamTrail
        from apps.packages.models import Package, UserPackage
        from apps.payments.models import PaymentTransaction, Invoice

        revenue = PaymentTransaction.objects.filter(is_success=True).aggregate(
            total=Sum('amount')
        )['total'] or 0

        return {
            'users': User.objects.filter(deleted_at__isnull=True).count(),
            'categories': Category.objects.count(),
            'blogs': Blog.objects.count(),
            'testimonials': Testimonial.objects.count(),
            'questions': Question.objects.count(),
            'exams': ExamTrail.objects.count(),
            'exam_trails': ExamTrail.objects.count(),
            'packages': Package.objects.count(),
            'subscriptions': UserPackage.objects.count(),
            'transactions': PaymentTransaction.objects.filter(is_success=True).count(),
            'invoices': Invoice.objects.count(),
            'revenue': revenue,
        }


admin_site = RootsExamsAdminSite(name='rootsadmin')
