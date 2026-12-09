"""Equal question formulations using existing versioned applicability receipts."""
from __future__ import annotations
import json
from datetime import datetime,timezone
from .storage import _timestamp


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def ensure_schema(c):
    c.execute('CREATE TABLE IF NOT EXISTS memory_thought_reuse_checks '
        '(thought_id TEXT NOT NULL,version INTEGER NOT NULL,question TEXT NOT NULL,frontier TEXT NOT NULL,'
        "proofs TEXT NOT NULL DEFAULT '[]',PRIMARY KEY(thought_id,version,question))")
    if 'proofs' not in {row[1] for row in c.execute('PRAGMA table_info(memory_thought_reuse_checks)')}:
        c.execute("ALTER TABLE memory_thought_reuse_checks ADD COLUMN proofs TEXT NOT NULL DEFAULT '[]'")


def proof_rows(c,thought_id,version):
    return [dict(row) for row in c.execute('SELECT question,frontier,proofs FROM memory_thought_reuse_checks '
        'WHERE thought_id=? AND version=?',(thought_id,version))]


def proofs(row):
    stored = json.loads(row['proofs'])
    return [proof for proof in stored if proof.get('kind') != 'answer_receipt'] if stored else (
        [{'frontier':row['frontier'],'context':None,'checked_at':None}] if row['frontier'] else [])


def answer_receipts(row):
    return [proof for proof in json.loads(row['proofs']) if proof.get('kind') == 'answer_receipt']


def _answer_visible(receipt, context):
    # A scoped receipt never grants visibility to another scope or to an
    # earlier historical snapshot, regardless of a later alias match.
    scopes = (context or {}).get('scopes')
    cutoff = (context or {}).get('recorded_as_of')
    return receipt['scopes'] == scopes and (cutoff is None or receipt['answered_at'] <= cutoff)


def applicable(proof,context,*,first=False):
    bound=proof.get('context')
    if bound is not None:
        return bound==context
    cutoff=(context or {}).get('recorded_as_of')
    stamp=proof.get('first_checked_at',proof.get('checked_at')) if first else proof.get('checked_at')
    return cutoff is None or (stamp is not None and _timestamp(stamp)<=cutoff)


def question_texts(thought,rows,context=None):
    result={thought.question} if thought.question else set()
    result.update(row['question'] for row in rows if
                  any(applicable(proof,context,first=True) for proof in proofs(row))
                  or any(_answer_visible(receipt,context) for receipt in answer_receipts(row)))
    return sorted(result)


def checked(rows,question,frontier,context=None):
    return any(row['question']==question and any(proof['frontier']==frontier and applicable(proof,context)
        for proof in proofs(row)) for row in rows)


def save_check(c,thought,question,frontier,context=None):
    if not isinstance(question,str) or not question.strip():
        raise ValueError('applicability question must be nonempty text')
    row=c.execute('SELECT question,frontier,proofs FROM memory_thought_reuse_checks '
        'WHERE thought_id=? AND version=? AND question=?',(thought.id,thought.version,question)).fetchone()
    prior=proofs(dict(row)) if row else []
    stamp=_now()
    old=next((proof for proof in prior if proof.get('context')==context),None)
    if old is None:
        prior.append({'frontier':frontier,'context':context,'first_checked_at':stamp,'checked_at':stamp})
    else:
        old['first_checked_at']=old.get('first_checked_at') or old.get('checked_at') or stamp
        if old['frontier']!=frontier or old.get('checked_at') is None:
            old.update(frontier=frontier,checked_at=stamp)
    body=json.dumps(prior + (answer_receipts(dict(row)) if row else []),ensure_ascii=False,sort_keys=True)
    if row and row['frontier']==frontier and row['proofs']==body:
        return False
    c.execute('INSERT INTO memory_thought_reuse_checks(thought_id,version,question,frontier,proofs) VALUES(?,?,?,?,?) '
        'ON CONFLICT(thought_id,version,question) DO UPDATE SET frontier=excluded.frontier,proofs=excluded.proofs',
        (thought.id,thought.version,question,frontier,body))
    return True


def save_answer_receipt(c, thought, asked, resolved, scopes):
    if (not isinstance(asked, str) or not asked.strip() or len(asked) > 8000
            or not isinstance(resolved, str) or not resolved.strip() or len(resolved) > 8000):
        raise ValueError('actual answer receipt requires a bounded asked and resolved question')
    if scopes is not None:
        if not isinstance(scopes, (list, tuple)) or not scopes or any(
                not isinstance(scope,str) or not scope.strip() for scope in scopes):
            raise ValueError('invalid answered question scopes')
        scopes = sorted(set(scopes))
    resolved = resolved.strip()
    if asked.strip() == resolved == thought.question:
        return False
    row = c.execute('SELECT question,frontier,proofs FROM memory_thought_reuse_checks '
                    'WHERE thought_id=? AND version=? AND question=?',
                    (thought.id,thought.version,resolved)).fetchone()
    prior = json.loads(row['proofs']) if row else []
    if row and any(receipt['asked']==asked and receipt['scopes']==scopes for receipt in answer_receipts(dict(row))):
        return False
    # For a pre-proof migration row, retain the original legacy frontier
    # interpretation before appending the first positively typed entry.
    if row and not prior:
        prior = proofs(dict(row))
    prior.append({'kind':'answer_receipt','asked':asked,'scopes':scopes,'answered_at':_now()})
    c.execute('INSERT INTO memory_thought_reuse_checks(thought_id,version,question,frontier,proofs) '
              'VALUES(?,?,?,?,?) ON CONFLICT(thought_id,version,question) DO UPDATE SET proofs=excluded.proofs',
              (thought.id,thought.version,resolved,row['frontier'] if row else '',
               json.dumps(prior,ensure_ascii=False,sort_keys=True)))
    return True


def decode_index_questions(value):
    if not value:return []
    if value.startswith('['):
        try:
            parsed=json.loads(value)
        except ValueError:
            return [value]
        if isinstance(parsed,list) and all(isinstance(item,str) for item in parsed):return parsed
    return [value]
