from django.test import TestCase, Client
from django.urls import reverse
from apps.users.models import User
from apps.content.models import Category


class DashboardAccessTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            phone='+962790000001',
            password='admin123',
            email='admin_test@rootsexams.com',
        )
        self.user = User.objects.create_user(
            phone='+962790000002',
            password='user123',
            email='user_test@rootsexams.com',
        )

    def test_dashboard_redirects_anonymous_to_login(self):
        response = self.client.get('/admin/')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith('/admin/login/'), response.url)

    def test_dashboard_loads_for_superuser(self):
        self.client.login(phone='+962790000001', password='admin123')
        response = self.client.get('/admin/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'RootsExams')

    def test_removed_exam_sections_are_404_without_error_logs(self):
        self.client.login(phone='+962790000001', password='admin123')
        with self.assertNoLogs('api', level='ERROR'):
            for url in ('/admin/exams/', '/admin/exams/create/', '/admin/user_exams/', '/admin/no-such-section/'):
                self.assertEqual(self.client.get(url).status_code, 404, url)

    def test_list_view_loads(self):
        self.client.login(phone='+962790000001', password='admin123')
        response = self.client.get('/admin/users/')
        self.assertEqual(response.status_code, 200)

    def test_category_create_view_loads(self):
        self.client.login(phone='+962790000001', password='admin123')
        response = self.client.get('/admin/categories/create/')
        self.assertEqual(response.status_code, 200)

    def test_category_create(self):
        self.client.login(phone='+962790000001', password='admin123')
        response = self.client.post('/admin/categories/create/', {
            'name': 'Test Category',
            'level': 1,
            'order': 1,
            'status': 1,
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Category.objects.filter(name='Test Category').exists())

    def test_reports_view_loads(self):
        self.client.login(phone='+962790000001', password='admin123')
        response = self.client.get('/admin/reports/')
        self.assertEqual(response.status_code, 200)


class DashboardLogoutTests(TestCase):
    def test_logout_button_posts_and_logs_out(self):
        admin = User.objects.create_superuser(phone='+962790000009', password='admin123', email='a9@rootsexams.com')
        client = Client()
        client.force_login(admin)
        page = client.get('/admin/').content.decode()
        self.assertIn('method="post" action="/admin/logout/"', page)
        self.assertNotIn('href="/admin/logout/"', page)
        self.assertIn('/admin/password/', page)
        self.assertEqual(client.get('/admin/password/').status_code, 200)
        # A plain visit does not log out (no CSRF-less logout) and does not show an error page.
        self.assertRedirects(client.get('/admin/logout/'), '/admin/', fetch_redirect_response=False)
        res = client.post('/admin/logout/')
        self.assertRedirects(res, '/admin/login/?next=/admin/', fetch_redirect_response=False)
        self.assertEqual(client.get('/admin/').status_code, 302)  # really logged out


class DashboardLoginTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.staff = User.objects.create_user(phone='+962790000301', password='Str0ng-pass', email='s@t.com', is_staff=True)
        self.student = User.objects.create_user(phone='+962790000302', password='Str0ng-pass', email='st@t.com')

    def test_page_is_the_dashboard_one(self):
        res = self.client.get('/admin/login/')
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'dashboard/auth/login.html')

    def test_staff_signs_in_with_a_local_number(self):
        res = self.client.post('/admin/login/', {'username': '0790000301', 'password': 'Str0ng-pass', 'next': '/admin/questions/'})
        self.assertRedirects(res, '/admin/questions/', fetch_redirect_response=False)

    def test_student_cannot_sign_in(self):
        res = self.client.post('/admin/login/', {'username': '+962790000302', 'password': 'Str0ng-pass'})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_wrong_password_locks_after_five_tries(self):
        for _ in range(5):
            self.client.post('/admin/login/', {'username': '0790000301', 'password': 'nope'})
        res = self.client.post('/admin/login/', {'username': '0790000301', 'password': 'Str0ng-pass'})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_old_django_login_redirects_here_and_django_admin_is_owner_only(self):
        res = self.client.get('/system-admin/login/?next=/system-admin/')
        self.assertTrue(res.url.startswith('/admin/login/'), res.url)
        self.client.force_login(self.staff)
        self.assertNotEqual(self.client.get('/system-admin/').status_code, 200)

    def test_password_change(self):
        self.client.force_login(self.staff)
        res = self.client.post('/admin/password/', {'old_password': 'Str0ng-pass', 'new_password1': 'N3w-pass-xyz', 'new_password2': 'N3w-pass-xyz'})
        self.assertRedirects(res, '/admin/', fetch_redirect_response=False)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password('N3w-pass-xyz'))


class DashboardRolesTests(TestCase):
    """Each staff role only reaches its own part of the dashboard."""

    def setUp(self):
        from django.contrib.auth.models import Group
        from django.core.management import call_command
        call_command('setup_roles', stdout=__import__('io').StringIO())
        self.users = {}
        for i, role in enumerate(('مدير', 'محاسب', 'إدخال بيانات'), start=1):
            user = User.objects.create_user(phone=f'+96279000010{i}', password='x12345678', email=f'r{i}@t.com', is_staff=True)
            user.groups.add(Group.objects.get(name=role))
            self.users[role] = user

    def client_for(self, role):
        client = Client()
        client.force_login(self.users[role])
        return client

    def test_data_entry_reaches_only_the_question_bank(self):
        c = self.client_for('إدخال بيانات')
        for url in ('/admin/questions/', '/admin/questions/create/', '/admin/categories/', '/admin/answers/'):
            self.assertEqual(c.get(url).status_code, 200, url)
        for url in ('/admin/users/', '/admin/transactions/', '/admin/invoices/', '/admin/reports/', '/admin/settings/'):
            self.assertEqual(c.get(url).status_code, 404, url)
        page = c.get('/admin/').content.decode()
        for link in ('href="/admin/transactions/"', 'href="/admin/users/"', '/admin/settings/', f'/admin/users/{self.users["إدخال بيانات"].pk}/edit/'):
            self.assertNotIn(link, page)
        self.assertEqual(c.get('/admin/questions/1/delete/').status_code, 404)

    def test_accountant_reaches_money_not_questions(self):
        c = self.client_for('محاسب')
        for url in ('/admin/transactions/', '/admin/invoices/', '/admin/discount_codes/', '/admin/subscriptions/', '/admin/users/', '/admin/reports/'):
            self.assertEqual(c.get(url).status_code, 200, url)
        for url in ('/admin/questions/', '/admin/questions/create/', '/admin/settings/', '/admin/users/create/'):
            self.assertIn(c.get(url).status_code, (403, 404), url)

    def test_admin_reaches_everything_but_cannot_make_superusers(self):
        c = self.client_for('مدير')
        for url in ('/admin/questions/', '/admin/users/', '/admin/transactions/', '/admin/settings/', '/admin/reports/'):
            self.assertEqual(c.get(url).status_code, 200, url)
        form = c.get('/admin/users/create/').content.decode()
        self.assertNotIn('name="is_superuser"', form)
        self.assertNotIn('name="groups"', form)

    def test_owner_can_hand_out_roles(self):
        owner = User.objects.create_superuser(phone='+962790000199', password='x12345678', email='o@t.com')
        c = Client()
        c.force_login(owner)
        form = c.get('/admin/users/create/').content.decode()
        self.assertIn('name="groups"', form)


class DashboardDataEntryTests(TestCase):
    """The redesigned lists: search, export, Excel import and the one-page question form."""

    def setUp(self):
        from apps.exams.models import Question, Answer
        self.owner = User.objects.create_superuser(phone='+962790000501', password='x12345678', email='o5@t.com')
        self.client.force_login(self.owner)
        self.exam = Category.objects.create(name='Board', level=1)
        self.spec = Category.objects.create(name='Medicine', level=2, parent=self.exam)
        self.subj = Category.objects.create(name='Cardiology', level=3, parent=self.spec)
        self.q = Question.objects.create(text_question='<p>Old question about the heart</p>', category=self.exam,
                                         sub_category=self.spec, sub_subcategory=self.subj, status=Question.ACTIVE)
        self.answers = [Answer.objects.create(question=self.q, answer_option=f'<p>{t}</p>') for t in ('Aorta', 'Vein', 'Lung')]
        self.q.correct_answer = self.answers[0]
        self.q.save()

    def test_list_search_filters_and_export(self):
        res = self.client.get('/admin/questions/', {'q': 'heart', 'f_sub_category': self.spec.pk})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Old question about the heart')
        self.assertContains(res, 'Cardiology')
        self.assertNotContains(self.client.get('/admin/questions/', {'q': 'kidney'}), 'Old question about the heart')
        res = self.client.get('/admin/questions/', {'q': 'heart', 'export': 'xlsx'})
        self.assertEqual(res.status_code, 200)
        self.assertIn('spreadsheet', res['Content-Type'])
        from openpyxl import load_workbook
        import io
        sheet = load_workbook(io.BytesIO(res.content)).active
        rows = list(sheet.values)
        self.assertEqual(rows[1][1], 'Old question about the heart')
        self.assertEqual(rows[1][2:5], ('Aorta', 'Vein', 'Lung'))
        self.assertEqual(self.client.get('/admin/users/', {'export': 'csv'}).status_code, 200)

    def _upload(self, rows):
        from apps.dashboard.tabular import write_xlsx, QuestionTable
        from django.core.files.uploadedfile import SimpleUploadedFile
        content = write_xlsx(QuestionTable.HEADERS, rows)
        return SimpleUploadedFile('q.xlsx', content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    def test_import_preview_then_confirm(self):
        from apps.exams.models import Question
        self.assertEqual(self.client.get('/admin/questions/import/', {'template': '1'}).status_code, 200)
        rows = [
            ['', 'New question?', 'One', 'Two', 'Three', '', '', '', 'B', 'Because', 'Board', 'Medicine', 'Cardiology', 'سهل', 'نشط', 'لا', ''],
            ['', 'Broken question', 'Only one', '', '', '', '', '', 'A', '', '', '', '', '', '', '', ''],
            [self.q.pk, 'Old question about the heart', 'Aorta', 'Vein', 'Lung', '', '', '', 'C', '', '', '', '', '', '', '', ''],
        ]
        res = self.client.post('/admin/questions/import/', {'file': self._upload(rows)})
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.context['created'], res.context['updated'], res.context['bad']), (1, 1, 1))
        self.assertEqual(Question.objects.count(), 1)  # nothing saved before confirming
        token = res.context['token']
        res = self.client.post('/admin/questions/import/', {'token': token})  # errors not skipped -> refused
        self.assertEqual(Question.objects.count(), 1)
        res = self.client.post('/admin/questions/import/', {'token': token, 'skip_errors': '1'})
        self.assertRedirects(res, '/admin/questions/', fetch_redirect_response=False)
        new = Question.objects.exclude(pk=self.q.pk).get()
        self.assertEqual(new.correct_answer.answer_option, '<p>Two</p>')
        self.assertEqual((new.sub_subcategory, new.difficulty), (self.subj, 1))
        self.q.refresh_from_db()
        self.assertEqual(self.q.text_question, '<p>Old question about the heart</p>')  # formatting kept
        self.assertEqual(self.q.correct_answer, self.answers[2])

    def _post(self, url, **extra):
        data = {
            'text_question': 'What pumps blood?', 'category': self.exam.pk, 'sub_category': self.spec.pk,
            'sub_subcategory': self.subj.pk, 'difficulty': '2', 'status': '1',
            'answers-TOTAL_FORMS': '6', 'answers-INITIAL_FORMS': '0', 'answers-MIN_NUM_FORMS': '0', 'answers-MAX_NUM_FORMS': '6',
            'answers-0-answer_option': 'Heart', 'answers-1-answer_option': 'Liver', 'correct': '0',
        }
        data.update(extra)
        return self.client.post(url, data)

    def test_question_form_save_and_add_another_keeps_classification(self):
        from apps.exams.models import Question
        self.assertEqual(self.client.get('/admin/questions/create/').status_code, 200)
        res = self._post('/admin/questions/create/', next='add')
        new = Question.objects.exclude(pk=self.q.pk).get()
        self.assertEqual(new.text_question, '<p>What pumps blood?</p>')
        self.assertEqual(new.correct_answer.answer_option, '<p>Heart</p>')
        self.assertTrue(res.url.startswith('/admin/questions/create/?'))
        page = self.client.get(res.url).content.decode()
        self.assertIn(f"exam: '{self.exam.pk}'", page)
        self.assertIn(f"subj: '{self.subj.pk}'", page)

    def test_question_form_needs_two_options_and_a_correct_one(self):
        from apps.exams.models import Question
        res = self._post('/admin/questions/create/', **{'answers-1-answer_option': ''})
        self.assertContains(res, 'لازم اختيارين على الأقل')
        res = self._post('/admin/questions/create/', correct='3')
        self.assertContains(res, 'علّم الإجابة الصحيحة')
        self.assertEqual(Question.objects.count(), 1)

    def test_editing_shows_plain_text_and_keeps_untouched_html(self):
        res = self.client.get(f'/admin/questions/{self.q.pk}/edit/')
        self.assertContains(res, 'Old question about the heart</textarea>')
        self.assertNotContains(res, '&lt;p&gt;Old question')
        data = {
            'text_question': 'Old question about the heart', 'category': self.exam.pk, 'sub_category': self.spec.pk,
            'sub_subcategory': self.subj.pk, 'status': '1', 'difficulty': '',
            'answers-TOTAL_FORMS': '6', 'answers-INITIAL_FORMS': '3', 'answers-MIN_NUM_FORMS': '0', 'answers-MAX_NUM_FORMS': '6',
            'correct': '1',
        }
        for i, a in enumerate(self.answers):
            data[f'answers-{i}-id'] = a.pk
            data[f'answers-{i}-question'] = self.q.pk
            data[f'answers-{i}-answer_option'] = ['Aorta', 'Vein', ''][i]  # third emptied -> removed
        res = self.client.post(f'/admin/questions/{self.q.pk}/edit/', data)
        self.assertEqual(res.status_code, 302, getattr(res, 'context', None) and res.context['answer_formset'].non_form_errors())
        self.q.refresh_from_db()
        self.assertEqual(self.q.text_question, '<p>Old question about the heart</p>')
        self.assertEqual(self.q.correct_answer, self.answers[1])
        self.assertEqual(self.q.answers.count(), 2)
