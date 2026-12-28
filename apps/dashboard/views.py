from datetime import timedelta
from django.db import transaction
from django.db.models import Count, F, Sum, Q
from django.db.models.functions import TruncDate
from django import forms
from django.forms import modelform_factory
import csv
import io
from django.http import Http404, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import reverse, reverse_lazy
import os
from django.utils import timezone
from django.utils.translation import gettext as _
from apps.dashboard.arabic import to_arabic
from django.utils.decorators import method_decorator
from django.views.generic import TemplateView, ListView, CreateView, UpdateView, DeleteView, View
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.mixins import UserPassesTestMixin

from apps.users.models import User
from apps.content.models import Category, Blog, Testimonial, SupportRequest
from apps.exams.models import Question, ExamTrail
from apps.packages.models import Package, UserPackage
from apps.payments.models import PaymentTransaction, Invoice

from apps.dashboard.registry import get_config
from apps.dashboard.forms import BaseDashboardForm, UserDashboardForm
from apps.dashboard.exam_forms import QuestionForm, answer_formset


class StaffRequiredMixin(UserPassesTestMixin):
    def test_func(self):
        user = self.request.user
        return user.is_active and (user.is_staff or user.is_admin())


# What a staff role may see on the overview and reports pages.
MONEY_PERM = 'payments.view_paymenttransaction'
USERS_PERM = 'users.view_user'


def can(user, perm):
    return user.is_superuser or user.has_perm(perm)


class DashboardView(StaffRequiredMixin, TemplateView):
    template_name = 'dashboard/index.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.now()
        last_30 = today - timedelta(days=30)

        ctx['stats'] = {
            'users': User.objects.filter(deleted_at__isnull=True).count(),
            'users_last_30': User.objects.filter(date_joined__gte=last_30).count(),
            'questions': Question.objects.count(),
            'exams': ExamTrail.objects.count(),
            'exam_trails': ExamTrail.objects.count(),
            'categories': Category.objects.count(),
            'blogs': Blog.objects.count(),
            'packages': Package.objects.count(),
            'subscriptions': UserPackage.objects.count(),
            'active_subscriptions': UserPackage.objects.filter(
                subscription_status=UserPackage.ACTIVE, deleted_at__isnull=True,
                end_date__gte=today.date(),
            ).count(),
            'transactions': PaymentTransaction.objects.filter(is_success=True).count(),
            'revenue': PaymentTransaction.objects.filter(is_success=True).aggregate(
                total=Sum('amount')
            )['total'] or 0,
            'invoices': Invoice.objects.count(),
            'pending_testimonials': Testimonial.objects.filter(status=Testimonial.PENDING).count(),
            'open_support': SupportRequest.objects.filter(status=SupportRequest.STATUS_OPEN).count(),
            'pass_rate': self._compute_pass_rate(),
        }

        user = self.request.user
        ctx['can_money'] = can(user, MONEY_PERM)
        ctx['can_users'] = can(user, USERS_PERM)
        if not ctx['can_money']:
            ctx['stats']['revenue'] = 0
        ctx['recent_users'] = User.objects.filter(deleted_at__isnull=True).order_by('-date_joined')[:8] if ctx['can_users'] else []
        ctx['recent_transactions'] = PaymentTransaction.objects.select_related('user', 'package').order_by('-created_at')[:8] if ctx['can_money'] else []
        ctx['recent_subscriptions'] = UserPackage.objects.select_related('user', 'package').order_by('-created_at')[:8]
        ctx['recent_trails'] = ExamTrail.objects.select_related('user').order_by('-created_at')[:8]

        ctx['chart_labels'] = [(last_30 + timedelta(days=i)).strftime('%Y-%m-%d') for i in range(31)]

        def to_daily_map(qs):
            return {str(item['date']): item['count'] for item in qs}

        users_daily = to_daily_map(
            User.objects.filter(date_joined__date__gte=last_30.date())
            .annotate(date=TruncDate('date_joined'))
            .values('date')
            .annotate(count=Count('id'))
            .order_by('date')
        )
        transactions_daily = to_daily_map(
            PaymentTransaction.objects.filter(created_at__date__gte=last_30.date(), is_success=True)
            .annotate(date=TruncDate('created_at'))
            .values('date')
            .annotate(count=Count('id'))
            .order_by('date')
        )
        trails_daily = to_daily_map(
            ExamTrail.objects.filter(created_at__date__gte=last_30.date())
            .annotate(date=TruncDate('created_at'))
            .values('date')
            .annotate(count=Count('id'))
            .order_by('date')
        )

        ctx['users_chart'] = [users_daily.get(d, 0) for d in ctx['chart_labels']]
        ctx['transactions_chart'] = [transactions_daily.get(d, 0) if ctx['can_money'] else 0 for d in ctx['chart_labels']]
        ctx['trails_chart'] = [trails_daily.get(d, 0) for d in ctx['chart_labels']]

        ctx['can_questions'] = can(user, 'exams.view_question')
        ctx['can_add_question'] = can(user, 'exams.add_question')
        ctx['can_support'] = can(user, 'content.view_supportrequest')
        if ctx['can_questions']:
            live = Question.objects.filter(deleted_at__isnull=True)
            ctx['bank'] = {
                'active': live.filter(status=Question.ACTIVE).count(),
                'inactive': live.filter(status=Question.INACTIVE).count(),
                'review': live.filter(needs_review=True).count(),
                'week': live.filter(created_at__gte=today - timedelta(days=7)).count(),
            }
        if ctx['can_money']:
            month_start = timezone.localtime(today).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            ctx['stats']['revenue_month'] = PaymentTransaction.objects.filter(
                is_success=True, created_at__gte=month_start).aggregate(total=Sum('amount'))['total'] or 0

        ctx['stats']['users_growth_subtext'] = _('+{count} in last 30 days').format(count=ctx['stats']['users_last_30'])
        ctx['stats']['transactions_subtext'] = _('{count} successful transactions').format(count=ctx['stats']['transactions'])

        return ctx

    def _compute_pass_rate(self):
        completed = ExamTrail.objects.filter(status='completed', total_questions__gt=0)
        total = completed.count()
        if not total:
            return 0
        passed = completed.filter(correct_answers__gte=F('total_questions') / 2.0).count()
        return round((passed / total) * 100, 1)


class ReportsView(StaffRequiredMixin, TemplateView):
    template_name = 'dashboard/reports/index.html'

    def dispatch(self, request, *args, **kwargs):
        # Revenue and the students ranking: admins and accountants only.
        if request.user.is_authenticated and not can(request.user, MONEY_PERM):
            raise Http404('Permission denied')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.now()
        last_30 = today - timedelta(days=30)

        ctx['stats'] = {
            'users': User.objects.filter(deleted_at__isnull=True).count(),
            'questions': Question.objects.count(),
            'exams': ExamTrail.objects.count(),
            'subscriptions': UserPackage.objects.count(),
            'active_subscriptions': UserPackage.objects.filter(
                subscription_status=UserPackage.ACTIVE, deleted_at__isnull=True,
                end_date__gte=today.date(),
            ).count(),
            'revenue': PaymentTransaction.objects.filter(is_success=True).aggregate(
                total=Sum('amount')
            )['total'] or 0,
            'pass_rate': self._pass_rate(),
        }

        ctx['chart_labels'] = [(last_30 + timedelta(days=i)).strftime('%Y-%m-%d') for i in range(31)]

        def to_daily_map(qs):
            return {str(item['date']): item['count'] for item in qs}

        ctx['users_chart'] = [
            to_daily_map(
                User.objects.filter(date_joined__date__gte=last_30.date())
                .annotate(date=TruncDate('date_joined'))
                .values('date')
                .annotate(count=Count('id'))
                .order_by('date')
            ).get(d, 0) for d in ctx['chart_labels']
        ]
        ctx['subscriptions_chart'] = [
            to_daily_map(
                UserPackage.objects.filter(created_at__date__gte=last_30.date())
                .annotate(date=TruncDate('created_at'))
                .values('date')
                .annotate(count=Count('id'))
                .order_by('date')
            ).get(d, 0) for d in ctx['chart_labels']
        ]
        ctx['revenue_chart'] = [
            to_daily_map(
                PaymentTransaction.objects.filter(created_at__date__gte=last_30.date(), is_success=True)
                .annotate(date=TruncDate('created_at'))
                .values('date')
                .annotate(count=Count('id'))
                .order_by('date')
            ).get(d, 0) for d in ctx['chart_labels']
        ]

        ctx['top_students'] = User.objects.filter(deleted_at__isnull=True).order_by('-score')[:10]
        ctx['top_categories'] = Category.objects.annotate(q_count=Count('questions')).order_by('-q_count')[:10]
        return ctx

    def _pass_rate(self):
        completed = ExamTrail.objects.filter(status='completed', total_questions__gt=0)
        total = completed.count()
        if not total:
            return 0
        passed = completed.filter(correct_answers__gte=F('total_questions') / 2.0).count()
        return round((passed / total) * 100, 1)


class ModelCRUDMixin(StaffRequiredMixin):
    """Shared logic for model-based CRUD views."""

    required_permission = None

    def dispatch(self, request, *args, **kwargs):
        self.section = self.kwargs.get('section')
        self.config = get_config(self.section)
        if not self.config:
            raise Http404('Section not found')
        self.model = self.config['model']
        self.model_meta = self.model._meta

        if self.required_permission and not self._check_permission(self.required_permission):
            raise Http404('Permission denied')

        return super().dispatch(request, *args, **kwargs)

    def get_form_class(self):
        if self.config.get('form_class'):
            return self.config['form_class']
        if self.model == User:
            return UserDashboardForm
        exclude = self.config.get('exclude', ['created_at', 'updated_at', 'deleted_at'])
        return modelform_factory(self.model, form=BaseDashboardForm, exclude=exclude)

    def get_queryset(self):
        return self.model.objects.all()

    def get_success_url(self):
        if self.request.method == 'POST' and self.request.POST.get('next') == 'add':
            return reverse('dashboard:create', args=[self.section])
        return reverse_lazy('dashboard:list', kwargs={'section': self.section})

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, 'اتحفظ.')
        return response

    def get_context_data(self, **kwargs):
        from apps.dashboard.menu import section_label
        ctx = super().get_context_data(**kwargs)
        ctx['config'] = self.config
        ctx['section'] = self.section
        ctx['model_meta'] = self.model_meta
        ctx['section_title'] = section_label(self.section, getattr(self.request, 'LANGUAGE_CODE', 'ar') or 'ar')
        ctx['list_url'] = reverse('dashboard:list', args=[self.section])
        ctx['has_status'] = any(f.name == 'status' for f in self.model._meta.fields)
        ctx['breadcrumb'] = self._build_breadcrumb(ctx.get('action'), ctx.get('object'))
        return ctx

    def _build_breadcrumb(self, action=None, obj=None):
        base = [{'label': self.config['verbose_name'], 'url': f'/admin/{self.section}/'}]
        if action == 'create':
            base.append({'label': 'Add New'})
        elif action == 'update' and obj:
            base.append({'label': f'#{obj.pk}'})
        elif action == 'delete' and obj:
            base.append({'label': f'#{obj.pk}'})
        return base

    def _check_permission(self, codename):
        perm = f"{self.model_meta.app_label}.{codename}_{self.model_meta.model_name}"
        return self.request.user.has_perm(perm) or self.request.user.is_superuser

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        # Only the owner (superuser) can make superusers or hand out roles.
        if self.model == User and not self.request.user.is_superuser:
            form.fields.pop('is_superuser', None)
            form.fields.pop('groups', None)
        return form


class ModelListView(ModelCRUDMixin, ListView):
    template_name = 'dashboard/crud/list.html'
    required_permission = 'view'
    context_object_name = 'object_list'
    PER_PAGE = (25, 50, 100)

    def get_paginate_by(self, queryset):
        try:
            value = int(self.request.GET.get('per_page', 25))
        except ValueError:
            value = 25
        return value if value in self.PER_PAGE else 25

    def get(self, request, *args, **kwargs):
        kind = request.GET.get('export')
        if kind in ('xlsx', 'csv') and self.config.get('exportable', False):
            from apps.dashboard.tabular import file_response, table_for
            content = table_for(self.section, self.model, self.config).export(self.get_queryset(), kind)
            stamp = timezone.localtime().strftime('%Y-%m-%d')
            return file_response(content, f'{self.section}-{stamp}.{kind}', kind)
        return super().get(request, *args, **kwargs)

    # ----- filters
    def _filter_specs(self):
        """[(param, field_name, label, options)] for this section."""
        from apps.dashboard.labels import field_label
        specs = []
        if self.section == 'questions':
            exam = self.request.GET.get('f_category')
            spec = self.request.GET.get('f_sub_category')
            exams = Category.objects.filter(level=1).order_by('order', 'name')
            specs.append(('f_category', 'category', 'الامتحان', [(str(c.pk), c.name) for c in exams]))
            specialties = Category.objects.filter(level=2).order_by('order', 'name')
            if exam:
                specialties = specialties.filter(parent_id=exam)
            specs.append(('f_sub_category', 'sub_category', 'التخصص', [(str(c.pk), c.name) for c in specialties]))
            subjects = Category.objects.filter(level=3).order_by('order', 'name')
            if spec:
                subjects = subjects.filter(parent_id=spec)
            elif exam:
                subjects = subjects.filter(parent__parent_id=exam)
            specs.append(('f_sub_subcategory', 'sub_subcategory', 'المادة', [(str(c.pk), c.name) for c in subjects[:400]]))
        for field_name in self.config.get('list_filter', []):
            if self.section == 'questions' and field_name in ('category', 'sub_category', 'sub_subcategory', 'answer_type'):
                continue
            field = self.model._meta.get_field(field_name)
            if field.choices:
                options = [(str(v), to_arabic(str(l))) for v, l in field.choices]
            elif field.get_internal_type() == 'BooleanField':
                options = [('1', 'نعم'), ('0', 'لا')]
            elif field.is_relation and field.related_model:
                options = [(str(o.pk), str(o)) for o in field.related_model.objects.all()[:100]]
            else:
                options = [(str(v), str(v)) for v in self.model.objects.values_list(field_name, flat=True).distinct()[:100] if v not in (None, '')]
            specs.append((f'f_{field_name}', field_name, field_label(self.model, field_name), options))
        return specs

    def get_queryset(self):
        qs = super().get_queryset()
        if hasattr(self.model, 'deleted_at'):
            qs = qs.filter(deleted_at__isnull=True)
        if self.section == 'questions':
            qs = qs.select_related('category', 'sub_category', 'sub_subcategory')

        q = (self.request.GET.get('q') or '').strip()
        search_fields = self.config.get('search_fields', [])
        if q and search_fields:
            query = Q()
            for field in search_fields:
                query |= Q(**{f'{field}__icontains': q})
            if q.isdigit():
                query |= Q(pk=int(q))
            qs = qs.filter(query)

        for param, field_name, _, _ in self._filter_specs():
            value = self.request.GET.get(param)
            if not value:
                continue
            field = self.model._meta.get_field(field_name)
            if field.is_relation:
                qs = qs.filter(**{f'{field_name}_id': value})
            elif field.get_internal_type() == 'BooleanField':
                qs = qs.filter(**{field_name: value == '1'})
            else:
                qs = qs.filter(**{field_name: value})

        ordering = self.request.GET.get('ordering')
        allowed = {f.name for f in self.model._meta.fields}
        if ordering and ordering.lstrip('-') in allowed:
            qs = qs.order_by(ordering, '-pk')
        else:
            qs = qs.order_by('-pk')
        return qs

    def _url(self, **changes):
        params = self.request.GET.copy()
        for key in ('page', 'export'):
            params.pop(key, None)
        for key, value in changes.items():
            if value in (None, ''):
                params.pop(key, None)
            else:
                params[key] = value
        encoded = params.urlencode()
        return f'?{encoded}' if encoded else self.request.path

    def get_context_data(self, **kwargs):
        from apps.dashboard.labels import field_label
        from apps.dashboard.menu import section_icon, section_label
        ctx = super().get_context_data(**kwargs)
        lang = (self.request.LANGUAGE_CODE if hasattr(self.request, 'LANGUAGE_CODE') else 'ar') or 'ar'
        ctx['section_title'] = section_label(self.section, lang)
        ctx['section_icon'] = section_icon(self.section)
        ctx['search_query'] = self.request.GET.get('q', '')
        ordering = self.request.GET.get('ordering', '')
        sortable = {f.name for f in self.model._meta.fields}
        ctx['columns'] = [{
            'name': col,
            'label': field_label(self.model, col),
            'sortable': col in sortable,
            'sort_url': self._url(ordering=('' if ordering == f'-{col}' else f'-{col}' if ordering == col else col)) if col in sortable else '',
            'sorted': 'asc' if ordering == col else 'desc' if ordering == f'-{col}' else '',
        } for col in self.config.get('list_display', ['__str__'])]
        filters, chips = [], []
        for param, field_name, label, options in self._filter_specs():
            current = self.request.GET.get(param, '')
            filters.append({'name': param, 'label': label, 'options': options, 'current': current})
            if current:
                chosen = next((l for v, l in options if v == current), current)
                remove = {param: ''}
                if param == 'f_category':
                    remove.update(f_sub_category='', f_sub_subcategory='')
                elif param == 'f_sub_category':
                    remove['f_sub_subcategory'] = ''
                chips.append({'label': label, 'value': chosen, 'remove_url': self._url(**remove)})
        if ctx['search_query']:
            chips.insert(0, {'label': 'بحث', 'value': ctx['search_query'], 'remove_url': self._url(q='')})
        ctx['filters'] = filters
        ctx['chips'] = chips
        ctx['clear_url'] = self.request.path
        ctx['can_export'] = self.config.get('exportable', False)
        ctx['can_import'] = self.config.get('importable', False) and self._check_permission('add')
        ctx['can_add'] = self._check_permission('add')
        ctx['can_change'] = self._check_permission('change')
        ctx['can_delete'] = self._check_permission('delete')
        ctx['has_status'] = any(f.name == 'status' for f in self.model._meta.fields)
        ctx['export_xlsx_url'] = self._url(export='xlsx')
        ctx['export_csv_url'] = self._url(export='csv')
        ctx['per_page'] = self.get_paginate_by(None)
        ctx['per_page_options'] = [(n, self._url(per_page=n)) for n in self.PER_PAGE]
        page = ctx.get('page_obj')
        ctx['page_links'] = [(p, self._url(page=p) if p != '...' else '') for p in self._page_range(page)]
        if page:
            ctx['prev_url'] = self._url(page=page.previous_page_number()) if page.has_previous() else ''
            ctx['next_url'] = self._url(page=page.next_page_number()) if page.has_next() else ''
        ctx['total_count'] = page.paginator.count if page else len(ctx['object_list'])
        ctx['edit_name'] = 'dashboard:question_update' if self.section == 'questions' else 'dashboard:update'
        ctx['create_url'] = reverse('dashboard:question_create') if self.section == 'questions' else reverse('dashboard:create', args=[self.section])
        return ctx

    def _page_range(self, page_obj):
        if not page_obj:
            return []
        total, current = page_obj.paginator.num_pages, page_obj.number
        if total <= 7:
            return list(range(1, total + 1))
        pages = [1]
        if current > 3:
            pages.append('...')
        pages.extend(range(max(2, current - 1), min(total - 1, current + 1) + 1))
        if current < total - 2:
            pages.append('...')
        pages.append(total)
        return pages


class ModelCreateView(ModelCRUDMixin, CreateView):
    template_name = 'dashboard/crud/form.html'
    required_permission = 'add'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['action'] = 'create'
        ctx['object'] = None
        return ctx


class ModelUpdateView(ModelCRUDMixin, UpdateView):
    template_name = 'dashboard/crud/form.html'
    required_permission = 'change'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx['action'] = 'update'
        return ctx


class ModelDeleteView(ModelCRUDMixin, DeleteView):
    template_name = 'dashboard/crud/delete.html'
    required_permission = 'delete'

    def get_form_class(self):
        return forms.Form

    def get_object(self, queryset=None):
        return get_object_or_404(self.model, pk=self.kwargs.get('pk'))

    def form_valid(self, form):
        if hasattr(self.object, 'deleted_at'):
            self.object.deleted_at = timezone.now()
            self.object.save(update_fields=['deleted_at'])
        else:
            self.object.delete()
        messages.success(self.request, 'اتمسح.')
        return HttpResponseRedirect(self.get_success_url())


class ModelArchiveView(ModelCRUDMixin, View):
    """Archive (soft-delete or deactivate) a single object."""
    required_permission = 'change'

    def get_object(self):
        return get_object_or_404(self.model, pk=self.kwargs.get('pk'))

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        if hasattr(obj, 'status'):
            obj.status = getattr(self.model, 'INACTIVE', 0)
            obj.save(update_fields=['status'])
        elif hasattr(obj, 'deleted_at'):
            obj.deleted_at = timezone.now()
            obj.save(update_fields=['deleted_at'])
        messages.success(request, 'اتوقف.')
        return HttpResponseRedirect(reverse_lazy('dashboard:list', kwargs={'section': self.section}))


class ModelRestoreView(ModelCRUDMixin, View):
    """Restore an archived object."""
    required_permission = 'change'

    def get_object(self):
        return get_object_or_404(self.model, pk=self.kwargs.get('pk'))

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        if hasattr(obj, 'status'):
            obj.status = getattr(self.model, 'ACTIVE', 1)
            obj.save(update_fields=['status'])
        elif hasattr(obj, 'deleted_at'):
            obj.deleted_at = None
            obj.save(update_fields=['deleted_at'])
        messages.success(request, 'اتفعّل.')
        return HttpResponseRedirect(reverse_lazy('dashboard:list', kwargs={'section': self.section}))


class ModelDuplicateView(ModelCRUDMixin, View):
    """Duplicate a single object (shallow copy)."""
    required_permission = 'add'

    def get_object(self):
        return get_object_or_404(self.model, pk=self.kwargs.get('pk'))

    def post(self, request, *args, **kwargs):
        obj = self.get_object()
        source = self.model.objects.get(pk=obj.pk)
        obj.pk = None
        obj._state.adding = True
        # Clear common unique fields
        for field in self.model._meta.fields:
            if field.unique and field.name not in ['id', 'pk']:
                setattr(obj, field.name, None)
        # Update name/title fields to indicate copy
        for attr in ['name', 'title', 'topic', 'code']:
            if hasattr(obj, attr):
                value = getattr(obj, attr)
                if value:
                    setattr(obj, attr, f'{value} (copy)')
                    break
        obj.save()
        if self.model == Question:  # a question is nothing without its options
            from apps.exams.models import Answer
            for answer in source.answers.order_by('id'):
                copy = Answer.objects.create(question=obj, answer_option=answer.answer_option)
                if answer.id == source.correct_answer_id:
                    obj.correct_answer = copy
            obj.status = Question.INACTIVE
            obj.save(update_fields=['correct_answer', 'status'])
            messages.success(request, f'اتعمل نسخة رقم {obj.pk} (موقوفة لحد ما تعدّلها).')
            return HttpResponseRedirect(reverse('dashboard:question_update', args=[obj.pk]))
        messages.success(request, 'اتعمل نسخة.')
        return HttpResponseRedirect(reverse_lazy('dashboard:list', kwargs={'section': self.section}))


class BulkActionView(ModelCRUDMixin, View):
    """Handle bulk archive/restore/delete for a section."""
    required_permission = 'change'

    def post(self, request, *args, **kwargs):
        action = request.POST.get('bulk_action')
        ids = request.POST.getlist('selected_ids')
        if not ids:
            return HttpResponseRedirect(request.META.get('HTTP_REFERER') or reverse_lazy('dashboard:list', kwargs={'section': self.section}))

        qs = self.model.objects.filter(pk__in=ids)
        if action == 'delete':
            if not self._check_permission('delete'):
                raise Http404('Permission denied')
            for obj in qs:
                if hasattr(obj, 'deleted_at'):
                    obj.deleted_at = timezone.now()
                    obj.save(update_fields=['deleted_at'])
                else:
                    obj.delete()
        elif action == 'archive':
            for obj in qs:
                if hasattr(obj, 'status'):
                    obj.status = getattr(self.model, 'INACTIVE', 0)
                    obj.save(update_fields=['status'])
        elif action == 'restore':
            for obj in qs:
                if hasattr(obj, 'status'):
                    obj.status = getattr(self.model, 'ACTIVE', 1)
                    obj.save(update_fields=['status'])
        messages.success(request, f'تم على {len(ids)} سجل.')
        return HttpResponseRedirect(request.META.get('HTTP_REFERER') or reverse_lazy('dashboard:list', kwargs={'section': self.section}))


class ModelImportView(ModelCRUDMixin, TemplateView):
    """Excel/CSV import: upload -> preview with every row's problems -> confirm."""
    template_name = 'dashboard/crud/import.html'
    required_permission = 'add'
    PREVIEW_ROWS = 200

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        return response

    def table(self):
        from apps.dashboard.tabular import table_for
        return table_for(self.section, self.model, self.config)

    def get(self, request, *args, **kwargs):
        if not self.config.get('importable'):
            raise Http404('Import not available')
        if request.GET.get('template'):
            from apps.dashboard.tabular import file_response
            return file_response(self.table().template(), f'{self.section}-template.xlsx', 'xlsx')
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from apps.dashboard.menu import section_label
        ctx = super().get_context_data(**kwargs)
        ctx['section_title'] = section_label(self.section, getattr(self.request, 'LANGUAGE_CODE', 'ar') or 'ar')
        ctx['list_url'] = reverse('dashboard:list', args=[self.section])
        return ctx

    def post(self, request, *args, **kwargs):
        from apps.dashboard import tabular
        if not self.config.get('importable'):
            raise Http404('Import not available')
        token = request.POST.get('token')
        if token:  # step 3: confirmed
            path = tabular.upload_path(token)
            if not path or request.session.get('dashboard_import') != {'token': token, 'section': self.section}:
                messages.error(request, 'الملف انتهت صلاحيته، ارفعه تاني.')
                return HttpResponseRedirect(request.path)
            headers, rows = tabular.read_rows(path)
            results, problem = self.table().check(rows, headers)
            if problem:
                messages.error(request, problem)
                return HttpResponseRedirect(request.path)
            good = [r for r in results if not r[3]]
            skip_bad = request.POST.get('skip_errors') == '1'
            if len(good) != len(results) and not skip_bad:
                messages.error(request, 'فيه صفوف فيها أخطاء. صلّحها في الملف، أو علّم "تجاهل الصفوف اللي فيها أخطاء".')
                return HttpResponseRedirect(request.path)
            self.table().apply(good)
            os.remove(path)
            request.session.pop('dashboard_import', None)
            created = sum(1 for r in good if r[1] == 'create')
            updated = len(good) - created
            messages.success(request, f'تم: {created} جديد، و{updated} اتعدّل' + (f'، واتجاهل {len(results) - len(good)} صف فيه أخطاء.' if len(good) != len(results) else '.'))
            return HttpResponseRedirect(reverse('dashboard:list', args=[self.section]))

        upload = request.FILES.get('file')  # step 2: preview
        if not upload or not upload.name.lower().endswith(('.xlsx', '.csv')):
            messages.error(request, 'اختار ملف Excel (.xlsx) أو CSV.')
            return HttpResponseRedirect(request.path)
        if upload.size > 15 * 1024 * 1024:
            messages.error(request, 'الملف أكبر من 15 ميجا. قسّمه على أكتر من ملف.')
            return HttpResponseRedirect(request.path)
        token, path = tabular.save_upload(upload)
        try:
            headers, rows = tabular.read_rows(path)
        except Exception:
            os.remove(path)
            messages.error(request, 'مقدرتش أقرا الملف. اتأكد إنه Excel أو CSV سليم.')
            return HttpResponseRedirect(request.path)
        if not rows:
            os.remove(path)
            messages.error(request, 'الملف فاضي.')
            return HttpResponseRedirect(request.path)
        results, problem = self.table().check(rows, headers)
        if problem:
            os.remove(path)
            messages.error(request, problem)
            return HttpResponseRedirect(request.path)
        request.session['dashboard_import'] = {'token': token, 'section': self.section}
        ctx = self.get_context_data(
            preview=True, token=token, filename=upload.name,
            rows=[{'number': n, 'action': a, 'label': l, 'errors': e} for n, a, l, e, _ in results[:self.PREVIEW_ROWS]],
            total=len(results), more=max(0, len(results) - self.PREVIEW_ROWS),
            created=sum(1 for r in results if r[1] == 'create' and not r[3]),
            updated=sum(1 for r in results if r[1] == 'update' and not r[3]),
            bad=sum(1 for r in results if r[3]),
            truncated=len(rows) > tabular.MAX_IMPORT,
        )
        return self.render_to_response(ctx)


class QuestionBaseView(StaffRequiredMixin):
    """One page for a question: text, picture, options with the correct one, classification, status."""

    required_perm = None
    model = Question
    form_class = QuestionForm
    template_name = 'dashboard/questions/form.html'

    def test_func(self):
        return super().test_func() and can(self.request.user, self.required_perm)

    def get_context_data(self, **kwargs):
        from apps.dashboard.exam_forms import LETTERS
        ctx = super().get_context_data(**kwargs)
        formset = ctx.get('answer_formset') or answer_formset(instance=getattr(self, 'object', None))
        ctx['answer_formset'] = formset
        ctx['section'] = 'questions'
        ctx['config'] = get_config('questions')
        ctx['letters'] = LETTERS
        filled = [i for i, f in enumerate(formset.forms)
                  if (f.instance.pk) or (f.is_bound and f.data.get(f.add_prefix('answer_option'), '').strip())]
        ctx['visible_options'] = max(4, (max(filled) + 1) if filled else 0)
        ctx['option_rows'] = [{'form': f, 'letter': LETTERS[i], 'index': i} for i, f in enumerate(formset.forms)]
        ctx['correct'] = str(formset.correct) if formset.correct is not None else ''
        cats = Category.objects.filter(level__in=(1, 2, 3)).order_by('order', 'name').values('id', 'name', 'level', 'parent_id')
        ctx['category_tree'] = list(cats)
        ctx['list_url'] = reverse('dashboard:list', args=['questions'])
        ctx['can_add_question'] = can(self.request.user, 'exams.add_question')
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object() if kwargs.get('pk') else None
        form = self.get_form()
        formset = answer_formset(request.POST, instance=self.object)
        if form.is_valid() and formset.is_valid():
            with transaction.atomic():
                self.object = form.save()
                formset.instance = self.object
                formset.save()
                correct = formset.correct_form.instance
                if self.object.correct_answer_id != correct.pk:
                    self.object.correct_answer = correct
                    self.object.save(update_fields=['correct_answer'])
            return self.done(form)
        messages.error(request, 'فيه حاجات محتاجة تتصلّح، بصّ على الأحمر تحت.')
        return self.render_to_response(self.get_context_data(form=form, answer_formset=formset))

    def done(self, form):
        if self.request.POST.get('next') == 'add' and can(self.request.user, 'exams.add_question'):
            keep = {name: form.cleaned_data[name].pk for name in ('category', 'sub_category', 'sub_subcategory')
                    if form.cleaned_data.get(name)}
            if form.cleaned_data.get('difficulty'):
                keep['difficulty'] = form.cleaned_data['difficulty']
            messages.success(self.request, f'اتحفظ السؤال رقم {self.object.pk}. اكتب اللي بعده (نفس التصنيف).')
            from urllib.parse import urlencode
            return HttpResponseRedirect(reverse('dashboard:question_create') + ('?' + urlencode(keep) if keep else ''))
        messages.success(self.request, f'اتحفظ السؤال رقم {self.object.pk}.')
        if self.request.POST.get('next') == 'stay':
            return HttpResponseRedirect(reverse('dashboard:question_update', args=[self.object.pk]))
        return HttpResponseRedirect(reverse('dashboard:list', args=['questions']))


class QuestionCreateView(QuestionBaseView, CreateView):
    required_perm = 'exams.add_question'

    def get_initial(self):
        initial = super().get_initial()
        for name in ('category', 'sub_category', 'sub_subcategory', 'difficulty'):
            value = self.request.GET.get(name)
            if value and value.isdigit():
                initial[name] = int(value)
        return initial


class QuestionUpdateView(QuestionBaseView, UpdateView):
    required_perm = 'exams.change_question'
