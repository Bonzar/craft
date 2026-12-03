"""Read the Craft Connect address from the environment or the main checkout."""

import os
import re
import subprocess
from pathlib import Path

BASE_ENV = 'CRAFT_API_BASE'

# `.env` — машинный, gitignored источник connect-ссылки Craft. В worktree его
# нет: общий git-dir живёт в главном checkout, рядом с которым и лежит файл.
# Читаем только нужную переменную, а не исполняем пользовательский `.env` как
# shell-код из хука.
DOTENV_BASE = re.compile(
    r'''^\s*(?:export\s+)?CRAFT_API_BASE\s*=\s*(?:"(?P<double>[^"]*)"|'(?P<single>[^']*)'|(?P<plain>[^\s#]*))(?:\s*#.*)?\s*$'''
)


def repository_env(directory):
    """Resolve the main checkout's dotenv without reading credential values."""
    try:
        result = subprocess.run(['git', '-C', str(directory), 'rev-parse', '--path-format=absolute', '--git-common-dir'],
                                capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0: return None
    path = Path(result.stdout.strip()).parent / '.env'
    return path if path.is_file() else None


def dotenv_base(path: Path) -> str | None:
    """Извлечь прямое значение `CRAFT_API_BASE` из обычного dotenv-файла.

    Поддерживаются `KEY=value`, `export KEY=value` и одинарные/двойные
    кавычки. Сложные shell-выражения намеренно не исполняем: `.env` — секрет,
    а не программа, которую SessionStart должен запускать.
    """
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return None
    for line in lines:
        found = DOTENV_BASE.match(line)
        if found is not None:
            return next(value for value in found.group('double', 'single', 'plain') if value is not None) or None
    return None


def craft_api_base(directory: Path) -> str | None:
    base = os.environ.get(BASE_ENV)
    if base:
        return base
    env_file = repository_env(directory)
    return dotenv_base(env_file) if env_file is not None else None
