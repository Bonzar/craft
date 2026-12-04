"""Поручение подагенту на остановке: каркас с диска, сборка, файл и текст блока.

Сборка и текст — функции lib, здесь только то, что знает хук: где лежат
каркас и скрипт отпечатка и куда хранилище кладёт файлы сессии.
"""

import argparse
import shlex
import sys
from dataclasses import replace
from pathlib import Path

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / '_core'))

from jarvis import Runtime, Storage, registry
from review_access import SourcesError, load_review, sources

MODULE_DIR = Path(__file__).resolve().parents[1]
FRAME_FILE = MODULE_DIR / 'data' / 'review-frame.md'
# Описания видов записей объёма: формат строк задаёт только контракт ревью.
RECORDS_FILE = MODULE_DIR / 'data' / 'review-records.md'
# Подагент считает отпечаток скриптом, хук — функцией из lib: функция одна.
FINGERPRINT_SCRIPT = MODULE_DIR / 'hooks' / 'fingerprint.py'


def read_own(review, path: Path, what: str) -> str:
    """Свой файл данных. Не читается — BriefError с путём, а не падение хука."""
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError) as error:
        raise review.BriefError(f'{what} {path} не читается ({error})') from error


def nudge_text(storage, state, runtime, review, volume: list,
               problem: str | None, *, proactive: bool = False) -> tuple[str, tuple[str, ...]]:
    """Блок с просьбой запустить подагента и список критериев собранного поручения.

    Поручение собирается здесь из каркаса, описаний видов записей и критериев,
    чьё правило applies совпало с объёмом: always — всегда, craft — при
    записях write, tags — когда запись несёт тег из правила. Оно кладётся в
    хранилище сессии. Не разобранные файлы stop называет в problem. Каркас не
    прочитать или поручение не записать — BriefError.
    """
    parts = review.assemble_brief(sources(runtime, review), volume,
                                  read_own(review, FRAME_FILE, 'каркас поручения'),
                                  read_own(review, RECORDS_FILE, 'описания записей'))
    brief = review.write_brief(storage, parts.text)
    volume_file = storage.path(review.VOLUME_FILE).resolve()
    facts = review.NudgeFacts(
        brief=str(brief), volume_file=str(volume_file),
        verdict_file=str(storage.path(review.VERDICT_FILE).resolve()),
        volume_id=state.volume_id,
        fingerprint_command=shlex.join(['python3', str(FINGERPRINT_SCRIPT), str(volume_file)]),
        writes=review.count_writes(volume), fingerprint=review.fingerprint(volume),
        criteria=parts.criteria)
    return review.nudge_text(facts, problem, proactive=proactive), parts.criteria


def review_context_text(command: str, problem: str | None) -> str:
    instruction = ('Перед финальным ответом примени скилл turn-review. '
                   f'Команда для подготовки поручения текущей сессии: {command}')
    return f'{problem}. {instruction}' if problem else instruction


def prepare(session_dir: Path) -> str:
    storage = Storage(session_dir.parent, session_dir.name)
    runtime = Runtime(storage, registry.load(MODULE_DIR), MODULE_DIR, False, {})
    review = load_review(runtime)
    with review.state_lock(storage):
        state = review.peek_state(storage)
        if state is None:
            raise ValueError('нет читаемого состояния ревью для этой сессии')
        volume, damage = review.parse_volume_file(storage.path(review.VOLUME_FILE))
        if damage:
            raise ValueError('в объёме есть нечитаемые строки, их обработает Stop')
        try:
            text, criteria = nudge_text(storage, state, runtime, review, volume, None, proactive=True)
        except review.BriefError as error:
            raise ValueError(str(error)) from error
        review.save_state(storage, replace(state, criteria=criteria))
        return text


def main() -> None:
    parser = argparse.ArgumentParser(description='Собрать поручение ревью до остановки хода')
    parser.add_argument('session_dir', type=Path)
    args = parser.parse_args()
    try:
        print(prepare(args.session_dir.resolve()))
    except (OSError, ValueError, SourcesError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
