"""Read-only trusted local SKILL.md discovery. No model or tool integration."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

DEFAULT_DIRECTORY=Path(__file__).resolve().parent.parent/'skills'
MAX_FILE_BYTES=64*1024
MAX_SKILLS=128
MAX_DIRECTORY_ENTRIES=512


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    instructions: str
    path: Path


def _scalar(source):
    """Single-line YAML string subset; reject tags/anchors/collections/blocks."""
    source=source.strip()
    if not source: raise ValueError('Skill metadata values must be nonempty strings.')
    if source.startswith('"'):
        try: value,end=json.JSONDecoder().raw_decode(source)
        except ValueError: raise ValueError('Invalid quoted skill metadata.') from None
        tail=source[end:]
    elif source.startswith("'"):
        match=re.match(r"'(?:[^']|'')*'",source)
        if match is None: raise ValueError('Invalid quoted skill metadata.')
        value=match[0][1:-1].replace("''", "'")
        tail=source[match.end():]
    else:
        value=re.split(r'\s+#',source,maxsplit=1)[0].rstrip()
        if (not value or not value[0].isalpha() or re.search(r':(?:\s|$)',value) or
                value.lower() in ('true','false','null','~')):
            raise ValueError('Unsupported YAML value; use a single-line quoted string.')
        tail=''
    if tail.strip() and (not tail[0].isspace() or not tail.lstrip().startswith('#')):
        raise ValueError('Invalid text after quoted skill metadata.')
    if not isinstance(value,str) or not value.strip() or any(not char.isprintable() for char in value):
        raise ValueError('Skill metadata must contain nonempty printable strings.')
    return value


def _parse(text,path):
    if any(unicodedata.category(char)=='Cc' and char not in '\n\r\t' for char in text):
        raise ValueError('Skill file contains unsupported control characters.')
    lines=text.splitlines(keepends=True)
    if not lines or lines[0].rstrip('\r\n')!='---':
        raise ValueError('Skill file must begin with YAML frontmatter delimited by --- .')
    end=next((index for index in range(1,len(lines)) if lines[index].rstrip('\r\n')=='---'),None)
    if end is None: raise ValueError('Skill frontmatter has no closing --- delimiter.')
    metadata={}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith('#'): continue
        match=re.fullmatch(r'(name|description):[ \t]*(.*)',line.rstrip('\r\n'))
        if match is None: raise ValueError('Unsupported or malformed skill frontmatter field.')
        key,value=match.groups()
        if key in metadata: raise ValueError('Duplicate skill metadata field.')
        metadata[key]=_scalar(value)
    if set(metadata)!={'name','description'}:
        raise ValueError('Skill frontmatter requires name and description.')
    if len(metadata['name'])>64 or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',metadata['name']):
        raise ValueError('Skill name must be a lowercase hyphenated identifier of at most 64 characters.')
    if len(metadata['description'])>1024: raise ValueError('Skill description exceeds 1024 characters.')
    instructions=''.join(lines[end+1:])
    if not instructions.strip(): raise ValueError('Skill Markdown instructions must not be empty.')
    return Skill(metadata['name'],metadata['description'],instructions,path)


def _root(directory):
    root=Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir(): raise ValueError('Trusted skill root must be a local directory.')
    return root


def load_skill(directory, *, trusted_root=DEFAULT_DIRECTORY):
    """Load one immediate child of an explicitly trusted local root, without writes.

    No symlinked skill directories/files, special files, recursive discovery,
    URLs, imports, commands, or includes are supported. The caller must trust
    the root's ownership and contents; loading does not grant any tool access.
    """
    root=_root(trusted_root)
    directory=Path(directory).expanduser()
    if directory.is_symlink(): raise ValueError('Symbolic skill directories are not allowed.')
    directory=directory.resolve(strict=True)
    if directory.parent!=root or not directory.is_dir():
        raise ValueError('Skill directory must be an immediate child of the trusted root.')
    path=directory/'SKILL.md'
    # O_NONBLOCK prevents a malicious FIFO from hanging before fstat rejects it.
    flags=os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW
    directory_flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    try:
        root_fd=os.open(root,directory_flags)
        try:
            directory_fd=os.open(directory.name,directory_flags,dir_fd=root_fd)
            try: fd=os.open('SKILL.md',flags,dir_fd=directory_fd)
            finally: os.close(directory_fd)
        finally: os.close(root_fd)
    except OSError: raise ValueError('Skill file could not be opened as a trusted local file.') from None
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode): raise ValueError('Skill must be a regular local file.')
        if info.st_size>MAX_FILE_BYTES: raise ValueError('Skill file exceeds the 64 KiB limit.')
        raw=stream.read(MAX_FILE_BYTES+1)
    if len(raw)>MAX_FILE_BYTES: raise ValueError('Skill file exceeds the 64 KiB limit.')
    try: text=raw.decode('utf-8')
    except UnicodeError: raise ValueError('Skill file must contain valid UTF-8.') from None
    return _parse(text,path)


def discover(directory=DEFAULT_DIRECTORY):
    """Return independently owned immutable Skill records, sorted by directory.

    Missing roots return []; malformed present skills fail rather than being
    silently skipped. Non-skill files/directories are ignored. No files created.
    """
    try: root=_root(directory)
    except FileNotFoundError: return []
    children=[]
    with os.scandir(root) as entries:
        for entry in entries:
            if len(children)>=MAX_DIRECTORY_ENTRIES: raise ValueError('Too many entries in trusted skill directory.')
            if entry.is_symlink(): raise ValueError('Symbolic links are not allowed in the skill directory.')
            children.append(entry.name)
    skills=[]; names=set()
    for name in sorted(children):
        child=root/name
        if not child.is_dir(): continue
        path=child/'SKILL.md'
        if not path.exists() and not path.is_symlink(): continue
        if len(skills)>=MAX_SKILLS: raise ValueError('Too many skills in trusted directory.')
        skill=load_skill(child,trusted_root=root)
        if skill.name in names: raise ValueError('Duplicate skill name in trusted directory.')
        names.add(skill.name); skills.append(skill)
    return skills
