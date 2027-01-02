"""Bring the questions added on the old platform after its database was restored (old ids >= 78000),
with their images, and repair the source_id of bank questions whose old id now points to other content.

The folder holds:
  new_questions.json.gz  [{old_id, key, text, options, correct, explanation, hint, old_path, fixed_order,
                           question_has_image, answer_has_image, q_images, a_images}]
  old_keys.json.gz       [[old_id, text key, deleted], ...] for every old question
  media/q/<file>, media/a/<file>  question / explanation images named after the old id

Steps, all in one transaction (rolled back unless --apply):
  1. source_id repair: a bank question whose source_id names an old question with a different text gets the
     id of the old question that has its text (one not used by another question), or no source_id.
  2. New questions: those whose text is not in the bank yet are created (same rules as import_questions),
     classified (section, topic, and the subject for Medical Students), with their images.
  3. Images also go to the bank questions that already had the text but no image.
Runs once (Setting key legacy_questions_import).
"""
import gzip
import json
import os
import re
import shutil
from collections import Counter, defaultdict
from html import unescape

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.content.models import ExamSection, QuestionsTopic, Setting
from apps.exams.classify import classify, pick_subject, plain
from apps.exams.management.commands.import_questions import Command as ImportQuestions
from apps.exams.models import Answer, Question

MARKER = 'legacy_questions_import'
MEDIA_DIR = 'questions/legacy'
UWORLD_ROOT, STUDENTS_ROOT = 'UWORLD', 'Medical Students'
UWORLD_SUBJECT = {'surgery': 'Surgery', 'internal medicine': 'Internal Medicine', 'pediatric': 'Pediatrics',
                  'obs/gyn': 'Obstetrics and Gynecology'}
CHUNK = 1000


class Rollback(Exception):
    pass


def text_key(text, size=400):
    text = unescape(re.sub(r'<[^>]+>', ' ', str(text or '')))
    return re.sub(r'[\W_]+', '', text.lower())[:size]


def option_keys(options):
    return [text_key(o, 60) for o in options]


def _bare(text):
    """Without a question number in front ("40what are ...") or broken accented letters ("antiâd")."""
    return re.sub(r'^\d+', '', re.sub('[\u00c0-\u00ff]', '', text))


def same_text(text_a, text_b):
    """One may be a cleaned copy of the other."""
    if text_a != text_b:
        text_a, text_b = _bare(text_a), _bare(text_b)
    return text_a == text_b or (len(text_a) >= 60 and len(text_b) >= 60 and (text_a[:60] in text_b or text_b[:60] in text_a))


def same_option(a, b):
    """The bank's options lost the old "a." / "b." in front when they were cleaned."""
    return a == b or (a[:1] in 'abcde' and a[1:] == b) or (b[:1] in 'abcde' and b[1:] == a)


def alike(text_a, options_a, text_b, options_b):
    """The same question: the same text and, when both have options, at least half of them in common.
    Stems like "All these are true except:" differ only in their options."""
    if not same_text(text_a, text_b):
        return False
    if not options_a or not options_b:
        return True
    common = sum(1 for a in options_a if any(same_option(a, b) for b in options_b))
    return common * 2 >= min(len(options_a), len(options_b))


class Index:
    """Find a question alike a given one (looked up by the start of its text)."""

    def __init__(self):
        self.by_start = defaultdict(list)

    def add(self, ident, text, options):
        self.by_start[text[:60]].append((ident, text, options))

    def find(self, text, options, skip=()):
        return [i for i, t, o in self.by_start.get(text[:60], ()) if i not in skip and alike(text, options, t, o)]


def img_tag(url):
    return f'<p><img src="{url}" alt="" style="max-width:100%"></p>'


class Command(BaseCommand):
    help = 'Import the old platform questions with id >= 78000 and their images (dry run by default).'

    def add_arguments(self, parser):
        parser.add_argument('folder')
        parser.add_argument('--site', required=True, help='Site address for image links, e.g. https://example.com')
        parser.add_argument('--apply', action='store_true', help='Write for real (default: dry run).')
        parser.add_argument('--report', help='Write the counts and lists to this JSON file.')
        parser.add_argument('--batch', help='Name of a later batch (each batch runs once).')

    def handle(self, folder, site, apply=False, report=None, batch=None, **options):
        marker = f'{MARKER}:{batch}' if batch else MARKER
        if Setting.objects.filter(key=marker).exists():
            raise CommandError(f'Already imported ({Setting.objects.get(key=marker).value}).')
        self.folder = folder.rstrip('/')
        self.base_url = site.rstrip('/') + settings.MEDIA_URL + MEDIA_DIR
        with gzip.open(f'{self.folder}/new_questions.json.gz', 'rt', encoding='utf-8') as f:
            self.records = json.load(f)
        with gzip.open(f'{self.folder}/old_keys.json.gz', 'rt', encoding='utf-8') as f:
            self.old_keys = json.load(f)
        self.r = Counter()
        self.lists = defaultdict(list)
        try:
            with transaction.atomic():
                self.repair_source_ids()
                self.import_questions()
                if apply:
                    self.copy_media()
                    Setting.objects.create(key=marker, value=f'{timezone.now():%Y-%m-%d %H:%M} UTC: ' + json.dumps(self.r))
                else:
                    raise Rollback
        except Rollback:
            pass
        self.stdout.write(('APPLIED' if apply else 'DRY RUN, nothing was written') + ':')
        for name, n in sorted(self.r.items()):
            self.stdout.write(f'  {n:7}  {name}')
        if report:
            with open(report, 'w', encoding='utf-8') as f:
                json.dump({'counts': self.r, 'lists': self.lists}, f, ensure_ascii=False, indent=1)

    # ------------------------------------------------------------------ 1. source_id repair
    def repair_source_ids(self):
        old, index = {}, Index()
        for i, text, options, deleted in sorted(self.old_keys, key=lambda o: (o[3], o[0])):  # live ones first
            old[i] = (text, options)
            if text:
                index.add(i, text, options)
        bank = list(Question.objects.filter(source_id__isnull=False).only('id', 'source_id', 'text_question'))
        options = self.bank_options()
        used = {q.source_id for q in bank}
        wrong = []
        for q in bank:
            if q.source_id in old and not same_text(text_key(q.text_question), old[q.source_id][0]):
                wrong.append(q)
                used.discard(q.source_id)
        assigned = []
        for q in wrong:
            pick = next(iter(index.find(text_key(q.text_question), options.get(q.id, []), skip=used)), None)
            self.lists['source_id_changes'].append([q.id, q.source_id, pick])
            if pick:
                used.add(pick)
                assigned.append((q, pick))
            q.source_id = None
        Question.objects.bulk_update(wrong, ['source_id'], batch_size=CHUNK)  # free the ids first (unique)
        for q, pick in assigned:
            q.source_id = pick
        Question.objects.bulk_update([q for q, _ in assigned], ['source_id'], batch_size=CHUNK)
        self.r['1 bank questions whose old id named other content'] = len(wrong)
        self.r['1a  ... given their right old id'] = len(assigned)
        self.r['1b  ... left without an old id (text not found or a duplicate)'] = len(wrong) - len(assigned)

    # ------------------------------------------------------------------ 2. new questions + 3. images
    def import_questions(self):
        nodes = ImportQuestions.category_lookup()
        sections = {s.name: s.id for s in ExamSection.objects.filter(category=None)}
        topics = {(t.section_id, t.topic): t.id for t in QuestionsTopic.objects.all()}
        clinical = sorted(name[2] for name in nodes if len(name) == 3 and name[:2] == ('Medical Students', 'Clinical'))
        bank, options = Index(), self.bank_options()
        root_of = {}
        for pk, text, root in Question.objects.values_list('id', 'text_question', 'category_id').iterator(chunk_size=5000):
            bank.add(pk, text_key(text), options.get(pk, []))
            root_of[pk] = root
        added = Index()
        used = set(Question.objects.filter(source_id__isnull=False).values_list('source_id', flat=True))

        todo, later = [], []
        for rec in self.records:
            key, opts = text_key(rec['text']), option_keys(rec['options'])
            root = nodes[(UWORLD_ROOT if rec['old_path'][0] == 'UWORLD' else STUDENTS_ROOT,)]
            # Only a copy in the same exam counts: one under another exam is not seen by these students.
            existing = next((pk for pk in bank.find(key, opts) if root_of[pk] == root), None) if key else None
            if existing:
                self.r['2 already in the bank (same exam, same text), not added again'] += 1
                if rec['q_images'] or rec['a_images']:
                    later.append((existing, rec))
                continue
            twin = next(iter(added.find(key, opts)), None) if key else None
            if twin:
                self.r['2 skipped: the same question twice in the old platform'] += 1
                first = twin[0]
                if not (first['q_images'] or first['a_images']):  # keep the copy's images
                    first['q_images'], first['a_images'], first['v_files'] = rec['q_images'], rec['a_images'], rec.get('v_files', [])
                continue
            if rec['old_id'] in used:
                self.r['2 skipped: old id held by another question'] += 1
                self.lists['skipped_id_taken'].append(rec['old_id'])
                continue
            r = self.prepare(rec, clinical)
            ids = tuple(nodes[tuple(r['path'][:n])] if r['path'][n - 1] else None for n in (1, 2, 3))
            todo.append((r, ids))
            if key:
                added.by_start[key[:60]].append(((r,), key, opts))

        for start in range(0, len(todo), CHUNK):
            ImportQuestions.create_chunk(todo[start:start + CHUNK], sections, topics)
        self.r['2 new questions added'] = len(todo)
        self.r['2a  ... active'] = Question.objects.filter(source_id__in=[r['source_id'] for r, _ in todo], status=Question.ACTIVE).count()
        self.r['2b  ... marked for review'] = sum(1 for r, _ in todo if r['problems'])

        by_old = {r['source_id']: r for r, _ in todo}
        new_questions = list(Question.objects.filter(source_id__in=list(by_old)))
        for q in new_questions:
            self.add_images(q, by_old[q.source_id])
        Question.objects.bulk_update(new_questions, ['question_image', 'question_has_image', 'text_question', 'notes', 'video_link', 'show_video'], batch_size=CHUNK)

        old_ones = Question.objects.in_bulk([pk for pk, _ in later])
        changed = []
        for pk, rec in later:
            q = old_ones[pk]
            if q.question_image or '<img' in (q.text_question or '') + (q.notes or '') or q.video_link:
                self.r['3 bank questions already with images, left as they are'] += 1
                continue
            self.add_images(q, rec)
            changed.append(q)
        Question.objects.bulk_update(changed, ['question_image', 'question_has_image', 'text_question', 'notes', 'video_link', 'show_video'], batch_size=CHUNK)
        self.r['3 images given to bank questions that had the text without them'] = len(changed)

    @staticmethod
    def bank_options():
        options = defaultdict(list)
        for question_id, option in Answer.objects.order_by('id').values_list('question_id', 'answer_option').iterator(chunk_size=20000):
            options[question_id].append(text_key(option, 60))
        return options

    def prepare(self, rec, clinical):
        root, sub, l3 = rec['old_path']
        question = plain(rec['text'])
        extra = plain(*rec['options'], rec['explanation'])
        problems = []
        if root == 'UWORLD':
            path = ['UWORLD', 'Step 2', UWORLD_SUBJECT[(l3 or '').lower()]]
            section, topic = classify(question, extra, path)
        else:
            section, topic = classify(question, extra, ['Medical Students', 'Clinical', ''])
            path = ['Medical Students', 'Clinical', pick_subject(question, section, clinical)]
            if not topic:
                problems.append(f'The subject ({path[2]}) and section were chosen automatically from the old "{sub} > {l3}": check them.')
            self.r[f'2 subject: Medical Students > Clinical > {path[2]}'] += 1
        if path[0] == 'UWORLD':
            self.r[f'2 subject: UWORLD > Step 2 > {path[2]}'] += 1
        if not question.strip() and not rec['q_images']:
            problems.append('Empty question text.')
        if rec['question_has_image'] and not rec['q_images']:
            problems.append('The question image is missing (it was lost on the old platform).')
            self.r['2 question image lost (question hidden until it gets one)'] += 1
        if rec['answer_has_image'] and not rec['a_images']:
            problems.append('The explanation image is missing (it was lost on the old platform).')
            self.r['2 explanation image lost'] += 1
        keys = [text_key(o) for o in rec['options']]
        if any(not k for k in keys) and not any('<img' in o for o in rec['options']):
            problems.append('An option is empty.')
        if len(set(keys)) < len(keys):
            problems.append('Two options have the same text.')
        if len(rec['options']) < 2:
            problems.append('Fewer than two options.')
        return {
            'source_id': rec['old_id'], 'text': rec['text'], 'options': rec['options'], 'correct': rec['correct'],
            'explanation': rec['explanation'], 'hint': rec['hint'], 'path': path, 'fixed_order': rec['fixed_order'],
            'problems': problems, 'section': section, 'topic': topic, 'q_images': rec['q_images'], 'a_images': rec['a_images'],
            'v_files': rec.get('v_files', []),
        }

    def add_images(self, q, rec):
        q_images, a_images, videos = rec['q_images'], rec['a_images'], rec.get('v_files', [])
        for kind, names in (('q', q_images), ('a', a_images), ('v', videos)):
            for name in names:
                if not os.path.exists(f'{self.folder}/media/{kind}/{name}'):
                    raise CommandError(f'File missing in the folder: media/{kind}/{name}')
        if q_images:
            q.question_image = f'{self.base_url}/q/{q_images[0]}'
            q.question_has_image = True
            if len(q_images) > 1:
                q.text_question = (q.text_question or '') + ''.join(img_tag(f'{self.base_url}/q/{n}') for n in q_images[1:])
            self.r['3 question images linked'] += len(q_images)
        if a_images:
            q.notes = (q.notes or '') + ''.join(img_tag(f'{self.base_url}/a/{n}') for n in a_images)
            self.r['3 explanation images linked'] += len(a_images)
        if videos:  # the student pages show the explanation's HTML, not video_link
            q.video_link, q.show_video = f'{self.base_url}/v/{videos[0]}', True
            q.notes = (q.notes or '') + ''.join(
                f'<p><video controls preload="metadata" style="max-width:100%" src="{self.base_url}/v/{n}"></video></p>' for n in videos)
            self.r['3 explanation videos linked'] += len(videos)

    def copy_media(self):
        for kind in ('q', 'a', 'v'):
            src = f'{self.folder}/media/{kind}'
            if not os.path.isdir(src):
                continue
            dst = os.path.join(settings.MEDIA_ROOT, MEDIA_DIR, kind)
            os.makedirs(dst, exist_ok=True)
            for name in os.listdir(src):
                shutil.copy2(os.path.join(src, name), os.path.join(dst, name))
                self.r['4 files copied to media'] += 1
