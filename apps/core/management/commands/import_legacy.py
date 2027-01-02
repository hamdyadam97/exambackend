"""Bring the old platform's students and their history into this one.

Input (made from the old MySQL dump):
  legacy_main.json.gz  {table: {columns: [...], rows: [[...], ...]}}
  details.tsv.gz       exam_trial_details: trail, question, answer, is_correct, is_marked, created, updated

What is imported: users (+ profile), packages that subscriptions point to, subscriptions, payments
(HyperPay results, money logs, invoices), discount codes, testimonials, contact messages, blogs,
support requests, exam trails with every answer.

Without --apply everything runs inside a transaction that is rolled back (the answers of the exam
trails are only counted, not written), and a report is printed: nothing changes.

Rules:
- Old passwords keep working: Laravel bcrypt hashes are stored as Django "bcrypt$" hashes and are
  upgraded to the default hasher on the student's next sign-in.
- A phone already in this database is not imported again: the old account is linked to it.
- Old staff accounts come in as ordinary student accounts (listed in the report); give them a role
  from the dashboard if they still work here.
- Questions are found by source_id (the old question id); options by their text, else by position.
  Answers to questions that are no longer in the bank are dropped.
- Packages are matched by name. Packages with no match are created inactive (hidden from the store),
  linked to the closest category so a running subscription still opens the right questions.
- Runs once: the "legacy_import" setting records the run and blocks a second one.
- --batch NAME imports what the old platform added since (same files, only the new rows plus the users
  and packages they point to). Students are found again by phone, archived packages by name, and an exam
  that already came over and went on afterwards is replaced by its newer copy. Each batch runs once.
"""
import collections
import gzip
import json
import re
from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal

from django.contrib.auth.models import Group  # noqa: F401  (kept for future role mapping)
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.content.models import Blog, Category, ContactMessage, Setting, SupportRequest, Testimonial
from apps.dashboard.labels import plain
from apps.exams.models import (
    Answer, ExamTrail, ExamTrailCategoryLink, ExamTrailSubCategoryLink, ExamTrailSubSubCategoryLink,
    ExamTrialDetail, Question,
)
from apps.packages.models import DiscountCode, Package, UserPackage
from apps.payments.models import Invoice, MoneyLog, PaymentTransaction
from apps.users.models import User, UserProfile

MARKER = 'legacy_import'
CHUNK = 5000


class Rollback(Exception):
    pass


def dt(value):
    if not value or str(value).startswith('0000'):
        return None
    try:
        return datetime.strptime(str(value)[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=dt_timezone.utc)
    except ValueError:
        return None


def d(value):
    if not value or str(value).startswith('0000'):
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def dec(value, default=None):
    if value in (None, ''):
        return default
    try:
        return Decimal(str(value))
    except Exception:
        return default


def norm(text):
    return re.sub(r'[\W_]+', '', str(text or '').lower())


def ar_norm(text):
    """Name key that ignores hamza forms, taa marbuta, spaces and punctuation."""
    text = str(text or '')
    for a, b in (('أ', 'ا'), ('إ', 'ا'), ('آ', 'ا'), ('ة', 'ه'), ('ى', 'ي'), ('ـ', '')):
        text = text.replace(a, b)
    return norm(text)


def base_name(name):
    """Package name without its period ("... - 30 يوم")."""
    return ar_norm(re.sub(r'-?\s*\d+\s*(يوم|ايام|أيام|days|day)', ' ', str(name or ''), flags=re.I))


def phone_of(row):
    digits = re.sub(r'\D', '', str(row.get('mobile') or ''))
    dial = re.sub(r'\D', '', str(row.get('dial_code') or ''))
    if digits.startswith('00'):
        digits = digits[2:]
    if dial and digits.startswith(dial + '0'):
        digits = dial + digits[len(dial) + 1:]
    if dial and not digits.startswith(dial):
        digits = dial + digits.lstrip('0')
    return f'+{digits}' if len(digits) >= 8 else None


def django_hash(laravel):
    if not laravel or not laravel.startswith('$2'):
        return '!'  # unusable password: the student resets it by SMS
    if laravel.startswith('$2y$'):
        laravel = '$2b$' + laravel[4:]
    return 'bcrypt$' + laravel


class keep_dates:
    """Let us write the old created_at / updated_at (auto_now would overwrite them); restored on exit."""

    def __init__(self, *models):
        self.fields = [f for m in models for f in m._meta.fields
                       if getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False)]

    def __enter__(self):
        self.saved = [(f, f.auto_now, f.auto_now_add) for f in self.fields]
        for f in self.fields:
            f.auto_now = f.auto_now_add = False

    def __exit__(self, *exc):
        for f, now, now_add in self.saved:
            f.auto_now, f.auto_now_add = now, now_add


class Command(BaseCommand):
    help = 'Import students, subscriptions, payments and exam history from the old platform.'

    def add_arguments(self, parser):
        parser.add_argument('folder', help='Folder with legacy_main.json.gz and details.tsv.gz')
        parser.add_argument('--apply', action='store_true', help='Write for real (default: dry run).')
        parser.add_argument('--report', help='Write the report as JSON to this path.')
        parser.add_argument('--batch', help='Name of a later batch: only what was added since the first import.')

    def handle(self, folder, apply=False, report=None, batch=None, **options):
        marker = f'{MARKER}:{batch}' if batch else MARKER
        if batch and not Setting.objects.filter(key=MARKER).exists():
            raise CommandError('A batch comes after the first import.')
        if Setting.objects.filter(key=marker).exists():
            raise CommandError(f'Already imported ({Setting.objects.get(key=marker).value}).')
        self.batch = batch
        self.folder = folder.rstrip('/')
        self.apply = apply
        self.r = collections.OrderedDict()
        self.lists = collections.defaultdict(list)
        with gzip.open(f'{self.folder}/legacy_main.json.gz', 'rt', encoding='utf-8') as f:
            self.D = json.load(f)
        self.now = timezone.now()
        dates = keep_dates(User, UserProfile, Package, UserPackage, DiscountCode, PaymentTransaction, MoneyLog, Invoice,
                           Testimonial, ContactMessage, Blog, SupportRequest, ExamTrail, ExamTrialDetail)
        try:
            with dates, transaction.atomic():
                self.users()
                self.packages()
                self.payments()
                self.subscriptions()
                self.invoices()
                self.discount_codes()
                self.content()
                self.trails()
                if self.apply:
                    Setting.objects.create(key=marker, value=f'{self.now:%Y-%m-%d %H:%M} UTC: ' + json.dumps(self.r))
                else:
                    raise Rollback
        except Rollback:
            pass
        self.print_report(report)

    # ------------------------------------------------------------------ helpers
    def rows(self, table):
        t = self.D.get(table) or {'columns': [], 'rows': []}
        return [dict(zip(t['columns'], r)) for r in t['rows']]

    def count(self, key, n=1):
        self.r[key] = self.r.get(key, 0) + n

    # ------------------------------------------------------------------ users
    def users(self):
        old = self.rows('users')
        by_phone = {p: pk for pk, p in User.objects.exclude(phone=None).values_list('pk', 'phone')}
        emails = {e.lower() for e in User.objects.exclude(email=None).values_list('email', flat=True)}
        staff_roles = {1: 'مدير', 3: 'محاسب', 4: 'إدخال بيانات'}
        self.user_map = {}
        chosen = {}
        # One account per phone: when the old platform has two, the newest one wins.
        for row in sorted(old, key=lambda r: str(r.get('created_at') or '')):
            phone = phone_of(row)
            if phone:
                chosen[phone] = row
        new_users, profiles = [], []
        for row in old:
            phone = phone_of(row)
            if phone and phone in by_phone:
                self.user_map[row['id']] = by_phone[phone]
                self.count('users_linked_to_existing')
                self.lists['users_linked_to_existing'].append(f'old #{row["id"]} -> new #{by_phone[phone]}')
                continue
            if phone and chosen.get(phone) is not row:
                continue  # merged into the newer account below
            email = (row.get('email') or '').strip().lower() or None
            if email and email in emails:
                email = None
            if email:
                emails.add(email)
            if row.get('role_type') in staff_roles:
                self.lists['old_staff_accounts'].append(
                    f'{row.get("first_name") or ""} {row.get("last_name") or ""} ({phone}) - كان {staff_roles[row["role_type"]]}')
            thumb = row.get('thumb') if str(row.get('thumb') or '').startswith('http') else None
            u = User(
                phone=phone, phone_country_code=(row.get('mobile_country_code') or '').upper()[:10] or None,
                first_name=(row.get('first_name') or '')[:255] or None, last_name=(row.get('last_name') or '')[:255] or None,
                email=email, password=django_hash(row.get('password')),
                is_phone_verified=bool(row.get('mobile_verified_at')), is_email_verified=bool(row.get('email_verified_at')),
                thumb=thumb, score=int(row.get('score') or 0), role_type=User.ROLE_USER, status=User.ACTIVE,
                is_staff=False, is_superuser=False,
                date_joined=dt(row.get('created_at')) or self.now, deleted_at=dt(row.get('deleted_at')),
            )
            u._old = row
            new_users.append(u)
            if not phone:
                self.count('users_without_phone')
        created = User.objects.bulk_create(new_users, batch_size=1000)
        for u in created:
            self.user_map[u._old['id']] = u.pk
            row = u._old
            profiles.append(UserProfile(
                user_id=u.pk, specialization=(row.get('specialization') or '')[:255] or None,
                governorate=(row.get('governorate') or '')[:255] or None, birth_date=d(row.get('birth_date')),
                profile_completed=bool(row.get('profile_completed')), created_at=u.date_joined, updated_at=u.date_joined,
            ))
        UserProfile.objects.bulk_create(profiles, batch_size=1000)
        # Accounts merged by phone point to the account that was kept.
        kept = {phone_of(r): r['id'] for r in chosen.values()}
        for row in old:
            if row['id'] not in self.user_map:
                phone = phone_of(row)
                if phone in kept and kept[phone] in self.user_map:
                    self.user_map[row['id']] = self.user_map[kept[phone]]
                    self.count('users_merged_same_phone')
        self.r['users_old'] = len(old)
        self.r['users_created'] = len(created)
        self.r['users_old_password_kept'] = sum(1 for u in created if u.password.startswith('bcrypt$'))

    # ------------------------------------------------------------------ packages
    def packages(self):
        old = {p['id']: p for p in self.rows('packages')}
        cats1 = {c['id']: c['name'] for c in self.rows('categories')}
        subs = {c['id']: c for c in self.rows('sub_categories')}
        pkg_subs = collections.defaultdict(list)
        for link in self.rows('packages_sub_categories'):
            pkg_subs[link['package_id']].append(link['sub_category_id'])
        ups = self.rows('user_packages')
        needed = {u['package_id'] for u in ups}
        needed |= {h['item_id'] for h in self.rows('hyperpay_results')}
        needed |= {m['item_id'] for m in self.rows('money_logs')}
        today = self.now.date()
        running = {u['package_id'] for u in ups if u['subscription_status'] == 1 and (d(u['end_date']) or date.min) >= today and not u['deleted_at']}

        by_name = collections.defaultdict(list)
        by_base = collections.defaultdict(set)
        archived = collections.defaultdict(list)
        for p in Package.objects.all():
            if p.deleted_at:
                archived[ar_norm(p.name)].append(p)
                continue
            by_name[ar_norm(p.name)].append(p)
            if p.category_id:
                by_base[base_name(p.name)].add(p.category_id)
        categories = {c.pk: c for c in Category.objects.all()}
        level1 = {norm(c.name): c for c in Category.objects.filter(level=1)}
        level2 = collections.defaultdict(list)
        for c in Category.objects.filter(level=2).select_related('parent'):
            level2[norm(c.name)].append(c)

        def category_for(p):
            same_family = by_base.get(base_name(p['name']), set())
            if len(same_family) == 1:  # the new packages of the same exam (other periods) agree on a category
                return categories[next(iter(same_family))]
            root = level1.get(norm(cats1.get(p['category_id'])))
            names = [subs[s]['name'] for s in pkg_subs.get(p['id'], []) if s in subs]
            if len(names) == 1:
                options = level2.get(norm(names[0]), [])
                if root:
                    options = [c for c in options if c.parent_id == root.pk] or options
                if len(options) == 1:
                    return options[0]
            return root

        self.package_map = {}
        for pid in sorted(x for x in needed if x in old):
            p = old[pid]
            same = by_name.get(ar_norm(p['name']), [])
            if not same and self.batch:  # archived by the first import
                same = archived.get(ar_norm(p['name']), [])[:1]
            if len(same) == 1:
                self.package_map[pid] = same[0].pk
                self.count('packages_matched_by_name')
                continue
            category = category_for(p)
            new = Package.objects.create(
                name=(p['name'] or f'Package {pid}')[:255], price=dec(p['price'], Decimal('0')),
                status=Package.INACTIVE, period_days=p.get('period') or None,
                number_of_questions=p.get('number_of_questions') or None, trial_count=p.get('no_of_trial') or 0,
                is_trial=bool(p.get('is_trial')), category=category,
                created_at=dt(p['created_at']) or self.now, updated_at=dt(p['updated_at']) or self.now,
                deleted_at=None if pid in running else (dt(p['deleted_at']) or self.now),
            )
            self.package_map[pid] = new.pk
            self.count('packages_created_archived')
            if pid in running:
                self.lists['running_subscription_packages'].append(
                    f'{p["name"]} -> ' + (' > '.join(a.name for a in category.get_ancestors(include_self=True)) if category else 'بدون تصنيف!'))
                if category is None:
                    self.count('running_packages_without_category')

    # ------------------------------------------------------------------ payments
    def payments(self):
        self.payment_map = {}
        objs = []
        for h in self.rows('hyperpay_results'):
            user = self.user_map.get(h['user_id'])
            if not user:
                self.count('payments_skipped_no_user')
                continue
            summary = {}
            for key in ('result', 'result_details'):
                try:
                    summary[key] = json.loads(h[key]) if h.get(key) else None
                except (TypeError, ValueError):
                    summary[key] = h.get(key)
            summary['legacy_id'] = h['id']
            t = PaymentTransaction(
                user_id=user, package_id=self.package_map.get(h['item_id']), transaction_type=(h.get('type') or 'package')[:20],
                payment_id=str(h.get('payment_id') or '')[:100], payment_brand=(h.get('payment_brand') or '')[:50] or None,
                gateway_transaction_id=(h.get('transaction_id') or '')[:100] or None, amount=dec(h['amount'], Decimal('0')),
                currency='JOD', result_summary=summary, is_success=bool(h.get('is_success')),
                coupon_code=h.get('coupon') or None, created_at=dt(h['created_at']) or self.now, updated_at=dt(h['updated_at']) or self.now,
            )
            t._old = h['id']
            objs.append(t)
        for t in PaymentTransaction.objects.bulk_create(objs, batch_size=1000):
            self.payment_map[t._old] = t.pk
        self.r['payments_hyperpay'] = len(objs)
        logs = []
        for m in self.rows('money_logs'):
            logs.append(MoneyLog(
                user_id=self.user_map.get(m['user_id']), platform=(m.get('platform') or 'web')[:50],
                item_id=self.package_map.get(m['item_id']), unique_id=(str(m.get('unique_id') or ''))[:50] or None,
                payment_id=(str(m.get('payment_id') or ''))[:100] or None, status=int(m.get('status') or 0),
                coupon_code=m.get('coupon') or None, created_at=dt(m['created_at']) or self.now, updated_at=dt(m['updated_at']) or self.now,
            ))
        MoneyLog.objects.bulk_create(logs, batch_size=1000)
        self.r['money_logs'] = len(logs)

    # ------------------------------------------------------------------ subscriptions
    def subscriptions(self):
        self.sub_map = {}
        objs = []
        today = self.now.date()
        for u in self.rows('user_packages'):
            user, package = self.user_map.get(u['user_id']), self.package_map.get(u['package_id'])
            if not user or not package:
                self.count('subscriptions_skipped')
                continue
            s = UserPackage(
                user_id=user, package_id=package, start_date=d(u['start_date']), end_date=d(u['end_date']),
                price=dec(u['price'], Decimal('0')), price_before_discount=dec(u['price_before_discount']),
                discount=dec(u['discount']), pay_id=self.payment_map.get(u['pay_id']),
                subscription_status=1 if u['subscription_status'] == 1 else 0,
                created_at=dt(u['created_at']) or self.now, updated_at=dt(u['updated_at']) or self.now, deleted_at=dt(u['deleted_at']),
            )
            s._old = u['id']
            objs.append(s)
            if s.subscription_status == 1 and (s.end_date or date.min) >= today and not s.deleted_at:
                self.count('subscriptions_running_now')
        for s in UserPackage.objects.bulk_create(objs, batch_size=1000):
            self.sub_map[s._old] = s.pk
        self.r['subscriptions'] = len(objs)

    def invoices(self):
        taken = set(Invoice.objects.values_list('invoice_number', flat=True))
        objs = []
        for i in self.rows('invoices'):
            user, sub = self.user_map.get(i['user_id']), self.sub_map.get(i['user_package_id'])
            number = (i.get('invoice_number') or '').strip()
            if not user or not sub or not number or number in taken:
                self.count('invoices_skipped')
                continue
            taken.add(number)
            objs.append(Invoice(
                user_id=user, user_package_id=sub, invoice_number=number, total_amount=dec(i['total_amount'], Decimal('0')),
                status=i.get('status') if i.get('status') in ('draft', 'sent', 'paid') else 'draft',
                sent_to_accounting=bool(i.get('sent_to_accounting')), sent_at=dt(i.get('sent_at')),
                created_by_id=self.user_map.get(i.get('created_by')), sent_by_id=self.user_map.get(i.get('sent_by')),
                created_at=dt(i['created_at']) or self.now, updated_at=dt(i['updated_at']) or self.now,
            ))
        Invoice.objects.bulk_create(objs, batch_size=1000)
        self.r['invoices'] = len(objs)

    def discount_codes(self):
        taken = {c.upper() for c in DiscountCode.objects.values_list('code', flat=True)}
        used = collections.Counter((h.get('coupon') or '').upper() for h in self.rows('hyperpay_results') if h.get('is_success') and h.get('coupon'))
        objs = []
        for c in self.rows('discounts_codes'):
            code = (c.get('code') or '').strip()
            if not code or code.upper() in taken:
                self.count('discount_codes_skipped_existing')
                continue
            taken.add(code.upper())
            objs.append(DiscountCode(
                code=code, marketer=c.get('marketer') or '', type=int(c.get('type') or 1),
                percentage=dec(c.get('percentage')), amount=dec(c.get('amount')), quantity=int(c.get('quantity') or 0),
                used_count=used.get(code.upper(), 0), from_date=d(c.get('from_date')) or self.now.date(),
                to_date=d(c.get('to_date')) or self.now.date(), status=int(c.get('status') or 0),
                created_at=dt(c['created_at']) or self.now, updated_at=dt(c['updated_at']) or self.now,
            ))
        DiscountCode.objects.bulk_create(objs)
        self.r['discount_codes'] = len(objs)

    def content(self):
        users = {r['id']: r for r in self.rows('users')}
        have = {norm(t) for t in Testimonial.objects.values_list('content', flat=True)}
        items = []
        for t in self.rows('testimonials'):
            if norm(t.get('content')) in have:
                continue
            items.append(Testimonial(
                user_id=self.user_map.get(t.get('user_id')), name=(t.get('name') or '')[:255] or 'طالب',
                email=(t.get('email') or '')[:255] or None, content=t.get('content') or '', rating=dec(t.get('rating'), Decimal('5')),
                status=int(t.get('status') or 0), created_at=dt(t['created_at']) or self.now,
                updated_at=dt(t['updated_at']) or self.now, deleted_at=dt(t.get('deleted_at')),
            ))
        Testimonial.objects.bulk_create(items)
        self.r['testimonials'] = len(items)

        msgs = []
        for c in self.rows('contact_us'):
            u = users.get(c.get('user_id')) or {}
            name = f'{u.get("first_name") or ""} {u.get("last_name") or ""}'.strip()
            text = '\n\n'.join(x for x in (c.get('title'), c.get('description')) if x)
            msgs.append(ContactMessage(
                name=name[:255], email=(u.get('email') or '')[:255], mobile=phone_of(u) if u else None, message=text,
                created_at=dt(c['created_at']) or self.now, updated_at=dt(c['updated_at']) or self.now,
            ))
        ContactMessage.objects.bulk_create(msgs)
        self.r['contact_messages'] = len(msgs)

        have = {norm(t) for t in Blog.objects.values_list('title', flat=True)}
        blogs = []
        for b in self.rows('blogs'):
            if norm(b.get('title')) in have:
                continue
            blogs.append(Blog(
                title=(b.get('title') or '')[:255], description=b.get('description') or '', status=int(b.get('status') or 0),
                created_at=dt(b['created_at']) or self.now, updated_at=dt(b['updated_at']) or self.now,
            ))
        Blog.objects.bulk_create(blogs)
        self.r['blogs'] = len(blogs)

        qmap = dict(Question.objects.filter(source_id__isnull=False).values_list('source_id', 'pk'))
        reqs = []
        for s in self.rows('support_requests'):
            user = self.user_map.get(s.get('user_id'))
            if not user:
                continue
            reqs.append(SupportRequest(
                user_id=user, question_id=qmap.get(s.get('question_id')), question_text=s.get('question_text'),
                message=s.get('message') or '', status='closed' if str(s.get('status')) in ('closed', '1') else 'open',
                created_at=dt(s['created_at']) or self.now, updated_at=dt(s['updated_at']) or self.now,
            ))
        SupportRequest.objects.bulk_create(reqs)
        self.r['support_requests'] = len(reqs)

    # ------------------------------------------------------------------ exam history
    def answer_map(self, qmap):
        old = collections.defaultdict(list)
        for aid, qid, text in self.D['questions_answers']['rows']:
            if qid in qmap:
                old[qid].append((aid, norm(plain(text))))
        new = collections.defaultdict(list)
        for aid, qid, text in Answer.objects.filter(question__source_id__isnull=False).values_list('pk', 'question_id', 'answer_option').iterator(chunk_size=20000):
            new[qid].append((aid, norm(plain(text))))
        amap = {}
        for oq, nq in qmap.items():
            olds, news = sorted(old.get(oq, [])), sorted(new.get(nq, []))
            by_text = {}
            for aid, t in news:
                by_text.setdefault(t, aid)
            for i, (aid, t) in enumerate(olds):
                if t and t in by_text:
                    amap[aid] = by_text[t]
                elif len(olds) == len(news):
                    amap[aid] = news[i][0]
        return amap

    def trails(self):
        qmap = dict(Question.objects.filter(source_id__isnull=False).values_list('source_id', 'pk'))
        qcats = {pk: (c, s, ss) for pk, c, s, ss in Question.objects.filter(source_id__isnull=False).values_list('pk', 'category_id', 'sub_category_id', 'sub_subcategory_id').iterator(chunk_size=20000)}
        amap = self.answer_map(qmap)
        if self.batch:
            self.replace_trails()
        objs = []
        for t in self.rows('exam_trails'):
            user = self.user_map.get(t['user_id'])
            if not user:
                self.count('trails_skipped_no_user')
                continue
            try:
                stages = json.loads(t['stages']) if t.get('stages') else None
            except (TypeError, ValueError):
                stages = None
            e = ExamTrail(
                title=(t.get('title') or 'Exam')[:255], user_id=user, question_count=int(t.get('question_count') or 0),
                mode=t.get('mode') if t.get('mode') in ('tatur', 'exam') else 'tatur', is_timed_mode=bool(t.get('is_timed_mode')),
                question_mode=(t.get('question_mode') or 'all')[:10], stages=stages, current_stage=int(t.get('current_stage') or 1),
                status=t.get('status') or 'in_progress', created_at=dt(t['created_at']) or self.now,
                updated_at=dt(t['updated_at']) or self.now, deleted_at=dt(t.get('deleted_at')),
            )
            e._old = t['id']
            objs.append(e)
        created = ExamTrail.objects.bulk_create(objs, batch_size=2000)
        tmap = {e._old: e for e in created}
        self.r['exam_trails'] = len(created)

        stats = collections.defaultdict(lambda: [0, 0])  # trail pk -> [total, correct]
        cats = collections.defaultdict(lambda: (set(), set(), set()))
        seen = set()
        batch = []

        def flush():
            if self.apply and batch:
                ExamTrialDetail.objects.bulk_create(batch, batch_size=CHUNK)
            batch.clear()

        with gzip.open(f'{self.folder}/details.tsv.gz', 'rt', encoding='utf-8') as f:
            for line in f:
                trail_id, qid, aid, correct, marked, created_at, updated_at = line.rstrip('\n').split('\t')
                aid = int(aid) if aid and aid != '0' else None  # the old platform wrote 0 for "not answered"
                trail = tmap.get(int(trail_id))
                if not trail:
                    self.count('answers_skipped_no_trail')
                    continue
                question = qmap.get(int(qid))
                if not question:
                    self.count('answers_dropped_question_not_in_bank')
                    continue
                key = trail.pk * 100_000_000 + question
                if key in seen:
                    self.count('answers_dropped_duplicate')
                    continue
                seen.add(key)
                answer = amap.get(aid) if aid else None
                if aid and not answer:
                    self.count('answers_option_not_found_kept_result')
                is_correct = None if correct == '' else correct == '1'
                batch.append(ExamTrialDetail(
                    exam_trail_id=trail.pk, question_id=question, answer_id=answer, is_correct=is_correct,
                    is_marked=None if marked == '' else marked == '1',
                    created_at=dt(created_at) or trail.created_at, updated_at=dt(updated_at) or dt(created_at) or trail.updated_at,
                ))
                s = stats[trail.pk]
                s[0] += 1
                s[1] += is_correct is True
                c, sc, ssc = qcats.get(question, (None, None, None))
                bucket = cats[trail.pk]
                c and bucket[0].add(c)
                sc and bucket[1].add(sc)
                ssc and bucket[2].add(ssc)
                self.count('answers_imported')
                if len(batch) >= CHUNK:
                    flush()
        flush()

        links = ([], [], [])
        for pk, (c, sc, ssc) in cats.items():
            links[0].extend(ExamTrailCategoryLink(exam_trail_id=pk, category_id=x) for x in c)
            links[1].extend(ExamTrailSubCategoryLink(exam_trail_id=pk, sub_category_id=x) for x in sc)
            links[2].extend(ExamTrailSubSubCategoryLink(exam_trail_id=pk, sub_sub_category_id=x) for x in ssc)
        for model, items in zip((ExamTrailCategoryLink, ExamTrailSubCategoryLink, ExamTrailSubSubCategoryLink), links):
            model.objects.bulk_create(items, batch_size=CHUNK)
        # Same numbers the new player computes (total = questions in the attempt).
        for e in created:
            total, correct = stats.get(e.pk, (0, 0))
            e.total_questions, e.correct_answers, e.wrong_answers = total, correct, total - correct
        ExamTrail.objects.bulk_update(created, ['total_questions', 'correct_answers', 'wrong_answers'], batch_size=2000)
        # Attempts whose questions all left the bank would open empty: drop them.
        empty = [e.pk for e in created if not stats.get(e.pk)]
        ExamTrail.objects.filter(pk__in=empty).delete()
        self.r['exam_trails_dropped_empty'] = len(empty)
        self.r['exam_trails'] = len(created) - len(empty)

    def replace_trails(self):
        """An exam the first import brought over and the student went on with: drop our copy, the newer one comes in."""
        for t in self.rows('exam_trails'):
            user, created = self.user_map.get(t['user_id']), dt(t['created_at'])
            if not user or not created:
                continue
            old = ExamTrail.objects.filter(user_id=user, created_at=created, title=(t.get('title') or 'Exam')[:255])
            n = old.count()
            if n:
                old.delete()
                self.count('exam_trails_replaced_by_newer_copy', n)

    # ------------------------------------------------------------------ report
    def print_report(self, path):
        mode = 'APPLIED' if self.apply else 'DRY RUN (nothing saved)'
        self.stdout.write(f'== {mode}')
        for key, value in self.r.items():
            self.stdout.write(f'{key:45s} {value}')
        for key, items in self.lists.items():
            self.stdout.write(f'-- {key} ({len(items)})')
            for item in items[:60]:
                self.stdout.write(f'   {item}')
        if path:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump({'mode': mode, 'counts': self.r, 'lists': self.lists}, f, ensure_ascii=False, indent=1)
