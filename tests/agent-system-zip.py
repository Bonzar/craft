"""Check Markdown navigation with only the standalone skill ZIP available."""
import io
import posixpath
import re
from pathlib import Path
from zipfile import ZipFile

root = Path(__file__).resolve().parents[1] / 'modules/agent-system/skill'
archive = io.BytesIO()
with ZipFile(archive, 'w') as package:
    for path in root.rglob('*'):
        if path.is_file():
            package.write(path, path.relative_to(root).as_posix())

with ZipFile(archive) as package:
    files = {name: package.read(name).decode() for name in package.namelist()
             if name.endswith('.md')}

assert 'SKILL.md' in files
links = 0
for name, body in files.items():
    for url in re.findall(r'\]\(([^)]+)\)', body):
        if url.startswith(('https://', 'http://')):
            continue
        path, _, anchor = url.partition('#')
        target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path)) if path else name
        assert target in files, (name, url)
        if anchor:
            headings = re.findall(r'^#+ (.+)$', files[target], re.M)
            assert anchor in {h.lower().replace(' ', '-') for h in headings}, (name, url)
        links += 1
assert links >= 6
print(len(files), 'Markdown files,', links, 'local links OK')
