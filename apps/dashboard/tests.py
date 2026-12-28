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
