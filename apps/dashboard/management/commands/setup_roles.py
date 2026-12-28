"""Create or refresh the staff roles of the admin dashboard (safe to run again).

  مدير           everything in the dashboard, except making superusers and handing out roles
  محاسب          payments, invoices, subscriptions, discount codes; students read-only
  إدخال بيانات   question bank and categories: add and edit, never delete; no students, no money
"""
from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand, CommandError

ADMIN = 'مدير'
ACCOUNTANT = 'محاسب'
DATA_ENTRY = 'إدخال بيانات'

ADMIN_APPS = ['users', 'content', 'exams', 'packages', 'payments']

ACCOUNTANT_PERMS = {
    'users.user': ['view'],
    'users.userprofile': ['view'],
    'packages.package': ['view'],
    'packages.userpackage': ['view', 'add', 'change'],
    'packages.discountcode': ['view', 'add', 'change'],
    'payments.paymenttype': ['view'],
    'payments.paymenttransaction': ['view', 'change'],
    'payments.moneylog': ['view'],
    'payments.invoice': ['view', 'add', 'change'],
}

DATA_ENTRY_PERMS = {
    model: ['view', 'add', 'change'] for model in [
        'exams.question', 'exams.answer', 'exams.questiontopic', 'exams.examsectionlink',
        'content.category', 'content.questionstopic', 'content.examsection',
    ]
}


def perms_for(spec):
    found = []
    for label, actions in spec.items():
        app_label, model_name = label.split('.')
        model = apps.get_model(app_label, model_name)
        for action in actions:
            codename = f'{action}_{model._meta.model_name}'
            try:
                found.append(Permission.objects.get(content_type__app_label=app_label, codename=codename))
            except Permission.DoesNotExist:
                raise CommandError(f'Missing permission {app_label}.{codename} (run migrate first)')
    return found


class Command(BaseCommand):
    help = 'Create/refresh the admin, accountant and data-entry roles.'

    def handle(self, *args, **options):
        admin_perms = list(Permission.objects.filter(content_type__app_label__in=ADMIN_APPS))
        for name, perms in ((ADMIN, admin_perms), (ACCOUNTANT, perms_for(ACCOUNTANT_PERMS)),
                            (DATA_ENTRY, perms_for(DATA_ENTRY_PERMS))):
            group, created = Group.objects.get_or_create(name=name)
            group.permissions.set(perms)
            self.stdout.write(f"{'created' if created else 'updated'} {name}: {len(perms)} permissions")
