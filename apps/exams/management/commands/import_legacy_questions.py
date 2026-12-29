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
from apps.exams.models import Question

MARKER = 'legacy_questions_import'
MEDIA_DIR = 'questions/legacy'
UWORLD_SUBJECT = {'surgery': 'Surgery', 'internal medicine': 'Internal Medicine', 'pediatric': 'Pediatrics'}
CHUNK = 1000


class Rollback(Exception):
    pass


def text_key(text):
    text = unescape(re.sub(r'<[^>]+>', ' ', str(text or '')))
    return re.sub(r'[\W_]+', '', text.lower())[:120]


def same_text(a, b):
    if a[:80] == b[:80]:
        return True
    return len(a) >= 20 and len(b) >= 20 and (a[:40] in b or b[:40] in a)


def img_tag(url):
    return f'<p><img src="{url}" alt="" style="max-width:100%"></p>'


class Command(BaseCommand):
    help = 'Import the old platform questions with id >= 78000 and their images (dry run by default).'

    def add_arguments(self, parser):
        parser.add_argument('folder')
        parser.add_argument('--site', required=True, help='Site address for image links, e.g. https://example.com')
        parser.add_argument('--apply', action='store_true', help='Write for real (default: dry run).')
        parser.add_argument('--report', help='Write the counts and lists to this JSON file.')

    def handle(self, folder, site, apply=False, report=None, **options):
        if Setting.objects.filter(key=MARKER).exists():
            raise CommandError(f'Already imported ({Setting.objects.get(key=MARKER).value}).')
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
                    Setting.objects.create(key=MARKER, value=f'{timezone.now():%Y-%m-%d %H:%M} UTC: ' + json.dumps(self.r))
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
        old = {i: (k, deleted) for i, k, deleted in self.old_keys}
        by_key = defaultdict(list)
        for i, k, deleted in sorted(self.old_keys, key=lambda o: (o[2], o[0])):  # live ones first
            if k:
                by_key[k[:80]].append(i)
        bank = list(Question.objects.filter(source_id__isnull=False).only('id', 'source_id', 'text_question'))
        used = {q.source_id for q in bank}
        wrong = [q for q in bank if q.source_id in old and not same_text(text_key(q.text_question), old[q.source_id][0])]
        for q in wrong:
            used.discard(q.source_id)
        assigned = []
        for q in wrong:
            key = text_key(q.text_question)
            pick = next((i for i in by_key.get(key[:80], ()) if i not in used), None)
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
        bank_by_key = {}
        for pk, text in Question.objects.values_list('id', 'text_question').iterator(chunk_size=5000):
            bank_by_key.setdefault(text_key(text)[:80], pk)
        used = set(Question.objects.filter(source_id__isnull=False).values_list('source_id', flat=True))

        todo, later, new_keys = [], [], set()
        for rec in self.records:
            existing = bank_by_key.get(rec['key'][:80]) if rec['key'] else None
            if existing:
                self.r['2 already in the bank (same text), not added again'] += 1
                if rec['q_images'] or rec['a_images']:
                    later.append((existing, rec))
                continue
            if rec['key'] and rec['key'][:80] in new_keys:
                self.r['2 skipped: the same question twice in the old platform'] += 1
                continue
            if rec['old_id'] in used:
                self.r['2 skipped: old id held by another question'] += 1
                self.lists['skipped_id_taken'].append(rec['old_id'])
                continue
            r = self.prepare(rec, clinical)
            ids = tuple(nodes[tuple(r['path'][:n])] if r['path'][n - 1] else None for n in (1, 2, 3))
            todo.append((r, ids))
            if rec['key']:
                new_keys.add(rec['key'][:80])

        for start in range(0, len(todo), CHUNK):
            ImportQuestions.create_chunk(todo[start:start + CHUNK], sections, topics)
        self.r['2 new questions added'] = len(todo)
        self.r['2a  ... active'] = Question.objects.filter(source_id__in=[r['source_id'] for r, _ in todo], status=Question.ACTIVE).count()
        self.r['2b  ... marked for review'] = sum(1 for r, _ in todo if r['problems'])

        by_old = {r['source_id']: r for r, _ in todo}
        new_questions = list(Question.objects.filter(source_id__in=list(by_old)))
        for q in new_questions:
            self.add_images(q, by_old[q.source_id])
        Question.objects.bulk_update(new_questions, ['question_image', 'question_has_image', 'text_question', 'notes'], batch_size=CHUNK)

        old_ones = Question.objects.in_bulk([pk for pk, _ in later])
        changed = []
        for pk, rec in later:
            q = old_ones[pk]
            if q.question_image or '<img' in (q.text_question or '') + (q.notes or ''):
                self.r['3 bank questions already with images, left as they are'] += 1
                continue
            self.add_images(q, rec)
            changed.append(q)
        Question.objects.bulk_update(changed, ['question_image', 'question_has_image', 'text_question', 'notes'], batch_size=CHUNK)
        self.r['3 images given to bank questions that had the text without them'] = len(changed)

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
        }

    def add_images(self, q, rec):
        q_images, a_images = rec['q_images'], rec['a_images']
        for name in q_images + a_images:
            kind = 'q' if name in q_images else 'a'
            if not os.path.exists(f'{self.folder}/media/{kind}/{name}'):
                raise CommandError(f'Image file missing in the folder: media/{kind}/{name}')
        if q_images:
            q.question_image = f'{self.base_url}/q/{q_images[0]}'
            q.question_has_image = True
            if len(q_images) > 1:
                q.text_question = (q.text_question or '') + ''.join(img_tag(f'{self.base_url}/q/{n}') for n in q_images[1:])
            self.r['3 question images linked'] += len(q_images)
        if a_images:
            q.notes = (q.notes or '') + ''.join(img_tag(f'{self.base_url}/a/{n}') for n in a_images)
            self.r['3 explanation images linked'] += len(a_images)

    def copy_media(self):
        for kind in ('q', 'a'):
            src = f'{self.folder}/media/{kind}'
            dst = os.path.join(settings.MEDIA_ROOT, MEDIA_DIR, kind)
            os.makedirs(dst, exist_ok=True)
            for name in os.listdir(src):
                shutil.copy2(os.path.join(src, name), os.path.join(dst, name))
                self.r['4 image files copied to media'] += 1
