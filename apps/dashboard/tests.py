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
        self.assertIn('/system-admin/login/', response.url)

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
        self.assertIn('method="post" action="/system-admin/logout/"', page)
        self.assertNotIn('href="/system-admin/logout/"', page)
        self.assertIn('/system-admin/password_change/', page)
        self.assertEqual(client.get('/system-admin/password_change/').status_code, 200)
        # A plain visit does not log out (no CSRF-less logout) and does not show an error page.
        self.assertRedirects(client.get('/system-admin/logout/'), '/admin/', fetch_redirect_response=False)
        res = client.post('/system-admin/logout/')
        self.assertRedirects(res, '/system-admin/login/?next=/admin/', fetch_redirect_response=False)
        self.assertEqual(client.get('/admin/').status_code, 302)  # really logged out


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
