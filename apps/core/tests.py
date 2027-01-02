import gzip
import json
import os
import tempfile

import bcrypt
from django.core.management import call_command
from django.test import TestCase

from apps.content.models import Category, Setting
from apps.exams.models import Answer, ExamTrail, Question
from apps.packages.models import Package, UserPackage
from apps.users.models import User


def table(columns, rows):
    return {'columns': columns, 'rows': rows}


class ImportLegacyTests(TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        root = Category.objects.create(name='Residency Entrance - Medicine', level=1)
        self.sub = Category.objects.create(name='Royal Medical Services (RMS)', level=2, parent=root)
        self.q = Question.objects.create(text_question='<p>Q</p>', source_id=500, category=root, sub_category=self.sub)
        self.a1 = Answer.objects.create(question=self.q, answer_option='<p>Heart</p>')
        self.a2 = Answer.objects.create(question=self.q, answer_option='<p>Lung</p>')
        Package.objects.create(name='Same name - 30 يوم', price=10, category=root)
        laravel = bcrypt.hashpw(b'old-pass-1', bcrypt.gensalt(4)).decode().replace('$2b$', '$2y$', 1)
        users_cols = ['id', 'first_name', 'last_name', 'mobile', 'email', 'password', 'thumb', 'score', 'role_type', 'status',
                      'email_verified_at', 'created_at', 'updated_at', 'deleted_at', 'mobile_verified_at', 'mobile_country_code',
                      'dial_code', 'mobile_number', 'specialization', 'governorate', 'birth_date', 'profile_completed']
        data = {
            'users': table(users_cols, [
                [7, 'Sara', 'A', '962791112223', 'S@x.com', laravel, None, 3, 2, 1, None, '2025-01-02 10:00:00', None, None,
                 '2025-01-02 10:00:00', 'JO', '962', '791112223', 'Medicine', 'Amman', '2000-01-01', 1],
                [8, 'Old', 'Admin', '0790000555', None, laravel, None, 0, 1, 1, None, '2025-01-01 10:00:00', None, None,
                 None, 'JO', '962', '790000555', None, None, None, 0],
            ]),
            'categories': table(['id', 'name'], [[8, 'Residency Entrance - Medicine']]),
            'sub_categories': table(['id', 'cat_id', 'name'], [[40, 8, 'Royal Medical Services (RMS)']]),
            'packages_sub_categories': table(['sub_category_id', 'package_id'], [[40, 41]]),
            'packages': table(['id', 'name', 'price', 'status', 'icon', 'period', 'number_of_questions', 'no_of_trial', 'no_of_exams',
                               'created_at', 'updated_at', 'deleted_at', 'category_id', 'is_trial'], [
                [41, 'RMS - 7 يوم', '7', 1, None, 7, None, 0, 0, '2025-01-01 00:00:00', None, '2025-02-01 00:00:00', 8, 0],
                [42, 'Same name - 30 يوم', '10', 1, None, 30, None, 0, 0, '2025-01-01 00:00:00', None, None, 8, 0],
            ]),
            'user_packages': table(['id', 'user_id', 'package_id', 'start_date', 'end_date', 'subscription_status', 'created_at',
                                    'updated_at', 'deleted_at', 'price', 'price_before_discount', 'discount', 'pay_id'], [
                [1, 7, 41, '2026-01-01', '2099-01-01', 1, '2026-01-01 00:00:00', None, None, 7, None, None, 3],
                [2, 7, 42, '2025-01-01', '2025-02-01', 0, '2025-01-01 00:00:00', None, None, 10, None, None, None],
            ]),
            'hyperpay_results': table(['id', 'user_id', 'item_id', 'type', 'payment_id', 'payment_brand', 'transaction_id', 'amount',
                                       'result', 'result_details', 'is_success', 'created_at', 'updated_at', 'coupon'], [
                [3, 7, 41, 'package', 'abc', 'VISA', 'T1', 7.0, '{"code":"000.100.110"}', None, 1, '2026-01-01 00:00:00', None, None],
            ]),
            'exam_trails': table(['id', 'title', 'user_id', 'question_count', 'mode', 'is_timed_mode', 'question_mode', 'stages',
                                  'current_stage', 'status', 'created_at', 'updated_at', 'deleted_at', 'total_questions',
                                  'correct_answers', 'wrong_answers'], [
                [90, 'My exam', 7, 2, 'tatur', 0, 'all', None, 1, 'completed', '2026-02-01 00:00:00', None, None, 2, 1, 1],
            ]),
            'questions_answers': table(['id', 'question_id', 'answer_option'], [[1000, 500, 'heart'], [1001, 500, 'Lung']]),
        }
        with gzip.open(os.path.join(self.dir, 'legacy_main.json.gz'), 'wt', encoding='utf-8') as f:
            json.dump(data, f)
        with gzip.open(os.path.join(self.dir, 'details.tsv.gz'), 'wt', encoding='utf-8') as f:
            f.write('90\t500\t1001\t0\t\t\t\n')       # answered Lung, wrong
            f.write('90\t999\t\t\t\t\t\n')            # question no longer in the bank -> dropped

    def run_import(self, *args):
        call_command('import_legacy', self.dir, *args, stdout=open(os.devnull, 'w'))

    def test_dry_run_changes_nothing(self):
        self.run_import()
        self.assertEqual(User.objects.count(), 0)
        self.assertFalse(Setting.objects.filter(key='legacy_import').exists())

    def test_apply(self):
        self.run_import('--apply')
        sara = User.objects.get(phone='+962791112223')
        self.assertTrue(sara.check_password('old-pass-1'))  # old password still works
        self.assertEqual(sara.email, 's@x.com')
        self.assertEqual(sara.profile.governorate, 'Amman')
        admin = User.objects.get(phone='+962790000555')
        self.assertFalse(admin.is_staff)
        self.assertEqual(admin.role_type, User.ROLE_USER)
        running = UserPackage.objects.get(user=sara, end_date='2099-01-01')
        self.assertEqual(running.package.category, self.sub)  # archived package, right category
        self.assertEqual(running.package.status, Package.INACTIVE)
        self.assertIsNone(running.package.deleted_at)         # still opens the questions
        self.assertTrue(running.pay_id)
        self.assertEqual(UserPackage.objects.get(user=sara, end_date='2025-02-01').package.name, 'Same name - 30 يوم')
        trail = ExamTrail.objects.get(user=sara)
        detail = trail.details.get()
        self.assertEqual((detail.question, detail.answer, detail.is_correct), (self.q, self.a2, False))
        self.assertEqual((trail.total_questions, trail.correct_answers), (1, 0))
        self.assertEqual(list(trail.sub_categories.all()), [self.sub])
        with self.assertRaises(Exception):
            self.run_import('--apply')  # runs once

    def test_later_batch(self):
        self.run_import('--apply')
        packages = Package.objects.count()
        with gzip.open(os.path.join(self.dir, 'legacy_main.json.gz'), 'rt', encoding='utf-8') as f:
            data = json.load(f)
        users = data['users']
        sara = users['rows'][0]
        new_user = list(sara)
        new_user[:6] = [9, 'Nour', 'B', '962795550001', None, sara[5]]
        users['rows'] = [sara, new_user]
        ups = data['user_packages']
        ups['rows'] = [[3, 9, 41, '2027-01-01', '2099-01-01', 1, '2027-01-01 00:00:00', None, None, 7, None, None, None]]
        data['hyperpay_results']['rows'] = []
        trails = data['exam_trails']
        trails['rows'] = [trails['rows'][0], [91, 'New exam', 9, 1, 'tatur', 0, 'all', None, 1, 'completed', '2027-01-01 00:00:00',
                                              None, None, 1, 1, 0]]
        with gzip.open(os.path.join(self.dir, 'legacy_main.json.gz'), 'wt', encoding='utf-8') as f:
            json.dump(data, f)
        with gzip.open(os.path.join(self.dir, 'details.tsv.gz'), 'wt', encoding='utf-8') as f:
            f.write('90\t500\t1000\t1\t\t\t\n')   # the student went back and answered again: heart, right
            f.write('91\t500\t1000\t1\t\t\t\n')
        self.run_import('--apply', '--batch', 'b2')
        self.assertEqual(User.objects.filter(phone='+962791112223').count(), 1)   # found again by phone
        nour = User.objects.get(phone='+962795550001')
        self.assertTrue(UserPackage.objects.filter(user=nour, end_date='2099-01-01').exists())
        self.assertEqual(Package.objects.count(), packages)                        # no duplicate package
        trail = ExamTrail.objects.get(user__phone='+962791112223')                 # replaced, not doubled
        self.assertEqual((trail.total_questions, trail.correct_answers), (1, 1))
        self.assertEqual(ExamTrail.objects.get(user=nour).details.get().answer, self.a1)
        with self.assertRaises(Exception):
            self.run_import('--apply', '--batch', 'b2')


class CancelledSubscriptionTests(TestCase):
    def test_cancelled_subscription_opens_nothing(self):
        from django.utils import timezone
        from apps.packages.access import access_scope
        cat = Category.objects.create(name='X', level=1)
        package = Package.objects.create(name='P', price=1, category=cat)
        user = User.objects.create_user(phone='+962790000777', password='x12345678')
        sub = UserPackage.objects.create(user=user, package=package, start_date='2026-01-01', end_date='2099-01-01', subscription_status=1)
        self.assertEqual(access_scope(user).roots, {cat.pk})
        sub.deleted_at = timezone.now()
        sub.save()
        self.assertEqual(access_scope(user).roots, set())
