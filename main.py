from collections import Counter, OrderedDict, deque
from collections.abc import Set
from concurrent.futures import Future
from contextlib import contextmanager
import array
import ast
import base64
import copy
import ctypes
import ctypes.wintypes as wintypes
from datetime import datetime
from functools import lru_cache
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from urllib.parse import urlparse
import hashlib
import faulthandler
import logging
from logging.handlers import RotatingFileHandler

class LazyRequests:

    def __getattr__(self, name):
        import requests as module
        return getattr(module, name)

requests = LazyRequests()

def application_build_id():
    path = Path(sys.executable if getattr(sys, 'frozen', False) else __file__)
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()

APP_BUILD_ID = application_build_id()
THEO_URL = 'https://vacapi.blockyai.codes/fflags.hpp'
def normalize_offset_url(value):
    value = str(value).strip()
    parsed = urlparse(value)
    if len(value) > 2048 or parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('Invalid offsets URL')
    return value
REPOSITORY = 'Astraliscute/Syntax'
RAW_ROOT = f'https://raw.githubusercontent.com/{REPOSITORY}'
DOWNLOAD_MAX_BYTES = 4 * 1024 * 1024
MAX_OFFSETS = 100000
SOURCE_PREFIXES = ('DFFlag', 'FFlag', 'DFFloat', 'FFloat', 'DFString', 'FString', 'DFInt', 'FInt', 'DFLog', 'FLog')
NAME_RE = re.compile('[A-Za-z_][A-Za-z0-9_]{0,159}\\Z')
SOURCE_OFFSET_RE = re.compile('(?:uintptr_t|uint64_t)\\s+([A-Za-z_][A-Za-z0-9_]*)\\s*=\\s*0x([0-9a-fA-F]{1,16})\\s*;')
ROBLOX_VERSION_RE = re.compile(r'version-[a-f0-9]{8,64}\Z', re.I)

def roblox_version_from_path(path):
    parts = re.split(r'[\\/]', os.fspath(path))
    if parts[-1].casefold() != 'robloxplayerbeta.exe':
        return ''
    return next((part.lower() for part in reversed(parts[:-1]) if ROBLOX_VERSION_RE.fullmatch(part)), '')

def running_roblox_paths():
    if sys.platform != 'win32':
        return []
    _, kernel = windows_api()
    result = []
    for pid in find_roblox_processes():
        handle = kernel.OpenProcess(0x1000, False, pid)
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        try:
            readable = handle and kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
            result.append({'pid': pid, 'path': path.value if readable else ''})
        finally:
            if handle:
                kernel.CloseHandle(handle)
    return result

def installed_roblox_paths():
    if sys.platform != 'win32':
        return []
    bases = [Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))]
    bases.extend(Path(os.environ[name]) for name in ('ProgramFiles', 'ProgramFiles(x86)') if os.environ.get(name))
    result = []
    for base in dict.fromkeys(bases):
        root = base / 'Roblox' / 'Versions'
        try:
            directories = list(root.iterdir())
        except FileNotFoundError:
            continue
        for directory in directories:
            if not ROBLOX_VERSION_RE.fullmatch(directory.name):
                continue
            path = directory / 'RobloxPlayerBeta.exe'
            if path.is_file():
                result.append({'path': str(path), 'modified': directory.stat().st_mtime_ns})
    return result

def detect_roblox_version():
    running = running_roblox_paths()
    if running:
        versions = {roblox_version_from_path(item['path']) for item in running}
        if '' in versions:
            raise ValueError('Roblox version unavailable')
        if len(versions) != 1:
            raise ValueError('Multiple Roblox versions running')
        return {**running[0], 'version': versions.pop(), 'target': 'running'}
    installed = installed_roblox_paths()
    if not installed:
        raise ValueError('Roblox version unavailable')
    newest = max(item['modified'] for item in installed)
    candidates = [item for item in installed if item['modified'] == newest]
    versions = {roblox_version_from_path(item['path']) for item in candidates}
    if '' in versions or len(versions) != 1:
        raise ValueError('Roblox installation ambiguous')
    return {'version': versions.pop(), 'path': candidates[0]['path'], 'pid': 0, 'target': 'installed'}

def source_clean_name(name):
    return next((name[len(prefix):] for prefix in SOURCE_PREFIXES if name.startswith(prefix)), name)

def replace_shared_file(source, target):
    for attempt in range(6):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if sys.platform != 'win32' or attempt == 5:
                raise
            time.sleep(0.002 * (attempt + 1))

def atomic_json(path, data, *, indent=2):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    try:
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=indent, allow_nan=False, separators=(',', ':') if indent is None else None)
            stream.flush()
        replace_shared_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

def download(url, get=None, cancel=None, *, deadline=None, limit=DOWNLOAD_MAX_BYTES):
    now = time.monotonic()
    deadline = now + 25 if deadline is None else min(deadline, now + 25)
    if cancel and cancel.is_set():
        raise RuntimeError('Download cancelled')
    if deadline <= now:
        raise TimeoutError('Download timed out')
    with (get or requests.get)(url, stream=True, timeout=(min(4, deadline - now), min(8, deadline - now))) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_content(65536):
            if cancel and cancel.is_set():
                raise RuntimeError('Download cancelled')
            if time.monotonic() > deadline:
                raise TimeoutError('Download timed out')
            content.extend(chunk)
            if len(content) > limit:
                raise ValueError('Download too large')
    return bytes(content)

def validate_offsets(document):
    if not isinstance(document, dict) or not isinstance(document.get('flags'), dict):
        raise ValueError('Invalid offsets document')
    flags = document['flags']
    if not 1 <= len(flags) <= MAX_OFFSETS:
        raise ValueError('Invalid offsets count')
    for name, rva in flags.items():
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or type(rva) is not int or (not 4096 <= rva < 2147483648):
            raise ValueError('Invalid flag offset')
    version = document.get('version', '')
    if not isinstance(version, str) or (version and (not re.fullmatch('version-[a-fA-F0-9]{8,64}', version))):
        raise ValueError('Invalid Roblox version')
    if document.get('source') not in ('theo', 'local'):
        raise ValueError('Invalid offsets source')
    if document['source'] == 'local':
        identity = document.get('identity')
        if not isinstance(identity, dict) or identity.get('version') != version.lower() or type(identity.get('timestamp')) is not int or (not 0 <= identity['timestamp'] <= 4294967295) or (type(identity.get('image_size')) is not int) or (not 65536 <= identity['image_size'] <= 2147483648) or any((rva >= identity['image_size'] for rva in flags.values())):
            raise ValueError('Invalid dump identity')
    document['version'] = version.lower()
    return document

def parse_theo(text):
    if len(text.encode('utf-8')) > DOWNLOAD_MAX_BYTES:
        raise ValueError('Offsets too large')
    versions = set(item.lower() for item in re.findall(r'(?<![\w-])version-[a-fA-F0-9]{8,64}(?![\w-])', text))
    if len(versions) > 1:
        raise ValueError('Roblox version ambiguous')
    text = re.sub(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')|//[^\r\n]*|/\*.*?\*/',
        lambda match: match[1] or ' ', text, flags=re.S)
    sections = re.findall('namespace\\s+FFlags\\s*\\{([^{}]*)\\}', text, re.S)
    if not sections:
        raise ValueError('FFlags namespace missing')
    flags = {}
    for section in sections:
        for name, rva in SOURCE_OFFSET_RE.findall(section):
            rva = int(rva, 16)
            if name in flags and flags[name] != rva:
                raise ValueError('Conflicting flag offsets')
            flags[name] = rva
    container = re.search('namespace\\s+FFlagList\\s*\\{([^{}]*)\\}', text, re.S)
    layout = {name: int(rva, 16) for name, rva in SOURCE_OFFSET_RE.findall(container.group(1))} if container else {}
    return validate_offsets({'schema': 1, 'source': 'theo', 'version': versions.pop() if versions else '', 'flags': flags, 'layout': layout, 'created': time.time()})

def copy_offsets(document):
    return {key: value.copy() if isinstance(value, dict) else value for key, value in document.items()}

def matches_identity(document, identity):
    if document.get('source') == 'local':
        return bool(identity and document.get('identity') == identity)
    return bool(identity and identity.get('version') and (document.get('version') == identity['version'].lower()))

def download_version_offsets(url, version, parse, get=None, cancel=None):
    if not isinstance(version, str) or not ROBLOX_VERSION_RE.fullmatch(version):
        raise ValueError('Roblox version unavailable')
    version = version.lower()
    base, name = url.rsplit('/', 1)
    try:
        document = parse(download(base + '/' + version + '/' + name, get, cancel).decode('utf-8-sig'))
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code in (404, 410):
            raise ValueError('Offsets unavailable for Roblox ' + version) from error
        raise
    if cancel and cancel.is_set():
        raise RuntimeError('Download cancelled')
    if document.get('source') != 'theo':
        raise ValueError('VAC offsets unavailable for Roblox ' + version + '; update Roblox and try again')
    if document['version'] != version:
        raise ValueError('Roblox needs to be updated: VAC offsets are for ' + document['version'] + '; Offsets unavailable for Roblox ' + version)
    return document

def download_current_offsets(url, version, parse, get=None, cancel=None):
    """Download a single current-build offsets file and verify its build."""
    if not isinstance(version, str) or not ROBLOX_VERSION_RE.fullmatch(version):
        raise ValueError('Roblox version unavailable')
    version = version.lower()
    try:
        document = parse(download(url, get, cancel).decode('utf-8-sig'))
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code in (404, 410):
            raise ValueError('Offsets unavailable for Roblox ' + version) from error
        raise
    if cancel and cancel.is_set():
        raise RuntimeError('Download cancelled')
    if document.get('source') != 'theo':
        raise ValueError('VAC offsets unavailable for Roblox ' + version + '; update Roblox and try again')
    if document['version'] != version:
        raise ValueError('Roblox needs to be updated: VAC offsets are for ' + document['version'] + '; Offsets unavailable for Roblox ' + version)
    return document

class OffsetStore:

    def __init__(self, directory, source='theo', get=None, detect=None, url=None):
        self._temporary = tempfile.TemporaryDirectory(prefix='syntax-offsets-')
        self.directory = Path(self._temporary.name) / 'offsets'
        self.source = source
        self.url = normalize_offset_url(url or THEO_URL)
        self._get = get
        self._detect = detect
        self._lock = threading.RLock()
        self._dump_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._cached = {}
        self._at = {}
        self._failures = {}
        self._dump_failures = {}
        self.cancel = threading.Event()
        self.revision = 0
        self._state = {'state': 'waiting', 'message': 'Detecting Roblox version', 'version': '',
            'target': '', 'source': source, 'temporary': True, 'count': 0}

    def _status(self, **values):
        with self._state_lock:
            self._state.update(values)

    def snapshot(self):
        with self._state_lock:
            return self._state.copy()

    def target_identity(self):
        if self.cancel.is_set():
            raise RuntimeError('Download cancelled')
        try:
            identity = (self._detect or detect_roblox_version)()
            version = identity.get('version') if isinstance(identity, dict) else None
            if not isinstance(version, str) or not ROBLOX_VERSION_RE.fullmatch(version):
                raise ValueError('Roblox version unavailable')
            identity = {**identity, 'version': version.lower()}
        except (OSError, ValueError, RuntimeError) as error:
            self._status(state='unavailable', message=str(error), version='', target='', count=0)
            raise
        if self.snapshot()['version'] != identity['version']:
            self._status(state='resolving', message='Resolving Roblox offsets', source=self.source, count=0)
        self._status(version=identity['version'], target=identity.get('target', 'running'))
        return identity

    def close(self):
        self.cancel.set()
        with self._lock:
            self._cached.clear()
            self._at.clear()
            self._failures.clear()
            self._dump_failures.clear()
            self._temporary.cleanup()
            self._status(state='closed', message='Application is closing', count=0)

    def set_source(self, source):
        if source not in ('theo', 'local'):
            raise ValueError('Invalid offsets source')
        with self._lock:
            if source != self.source:
                self.source = source
                self.revision += 1
                self._status(state='resolving', message='Resolving Roblox offsets', source=source, count=0)

    def _read_dump(self, identity):
        if 'timestamp' in identity and 'image_size' in identity:
            key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
            path = self.directory / (key + '.json')
        else:
            path = self.directory / 'latest.json'
        document = validate_offsets(config_json(read_limited(path, DOWNLOAD_MAX_BYTES)))
        if document['source'] != 'local' or document['version'] != identity['version'].lower() or ('timestamp' in identity and not matches_identity(document, identity)):
            raise ValueError('Dump this Roblox version')
        return document

    def _fallback(self, identity, error, force=False, process_id=None):
        with self._dump_lock:
            return self._fallback_locked(identity, error, force, process_id)

    def _fallback_locked(self, identity, error, force=False, process_id=None):
        targets = running_roblox_paths()
        versions = {roblox_version_from_path(target['path']) for target in targets}
        if not targets or versions != {identity['version'].lower()}:
            raise error
        process_id = identity.get('pid') if process_id is None else process_id
        target = next((target for target in targets if target['pid'] == process_id), targets[0])
        if process_id and target['pid'] != process_id:
            raise ValueError('Roblox version changed')
        key = (target['pid'], identity['version'].lower(), identity.get('timestamp'), identity.get('image_size'))
        failure = self._dump_failures.get(key)
        if not force and failure and time.monotonic() - failure[0] < 30:
            self._status(state='unavailable', message=str(failure[1]), count=0)
            raise failure[1]
        process = None
        try:
            if self.cancel.is_set():
                raise RuntimeError('Dump cancelled')
            self._status(state='resolving', message='Resolving Roblox offsets', count=0)
            process = AdvancedInjector(target['pid'], lambda message: None, read_only=True)
            if process.identity.get('version') != identity['version'].lower() or ('timestamp' in identity and process.identity != identity):
                raise ValueError('Roblox version changed')
            fresh = False
            try:
                document = self._read_dump(process.identity)
            except (OSError, ValueError):
                hints = self._cached.get(identity['version'].lower(), {}).get('layout', {})
                document = EDumper(process, self.cancel).dump(hints)
                fresh = True
            document = validate_offsets(document)
            if document['source'] != 'local' or not matches_identity(document, process.identity):
                raise ValueError('Offsets mismatch')
            if self.cancel.is_set():
                raise RuntimeError('Dump cancelled')
            current = running_roblox_paths()
            if not process.alive() or {roblox_version_from_path(item['path']) for item in current} != versions or not any(item['pid'] == target['pid'] for item in current):
                raise ValueError('Roblox version changed')
            if fresh:
                self.save_dump(document)
            self._dump_failures.pop(key, None)
            self._status(state='ready', message='Offsets ready', source='local', count=len(document['flags']))
            return document
        except (OSError, ValueError, RuntimeError) as failure:
            self._dump_failures[key] = (time.monotonic(), failure)
            self._status(state='unavailable', message=str(failure), count=0)
            raise
        finally:
            if process is not None:
                process.close()

    def document(self, identity=None, force=False, process_id=None):
        if self.cancel.is_set():
            raise RuntimeError('Download cancelled')
        identity = self.target_identity() if identity is None else identity
        version = identity.get('version') if isinstance(identity, dict) else None
        if not isinstance(version, str) or not ROBLOX_VERSION_RE.fullmatch(version):
            self._status(state='unavailable', message='Roblox version unavailable', version='', count=0)
            raise ValueError('Roblox version unavailable')
        version = version.lower()
        self._status(version=version, target=identity.get('target', 'running'))
        with self._lock:
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            source = self.source
            if source == 'local':
                try:
                    document = self._read_dump(identity)
                except OSError as error:
                    self._status(state='unavailable', message='Dump offsets first', count=0)
                    raise ValueError('Dump offsets first') from error
                except ValueError as error:
                    self._status(state='unavailable', message=str(error), count=0)
                    raise
                self._status(state='ready', message='Offsets ready', source=source, count=len(document['flags']))
                return document
            key = version
            if not force and key in self._cached and time.monotonic() - self._at.get(key, 0) < 600:
                document = validate_offsets(copy_offsets(self._cached[key]))
                if document['version'] == version and document['source'] == source:
                    self._status(state='ready', message='Offsets ready', source=source, count=len(document['flags']))
                    return document
            failure = self._failures.get(key)
            if not force and failure and time.monotonic() - failure[0] < 30:
                self._status(state='unavailable', message=str(failure[1]), source=source, count=0)
                return self._fallback(identity, failure[1], process_id=process_id)
            path = self.directory / (key + '.json')
            self._status(state='resolving', message='Resolving Roblox offsets', source=source, count=0)

            try:
                document = download_current_offsets(self.url, version, parse_theo, self._get, self.cancel)
                atomic_json(path, document)
            except (requests.RequestException, ValueError, OSError) as error:
                self._failures[key] = (time.monotonic(), error)
                self._status(state='unavailable', message=str(error), count=0)
                if force:
                    return self._fallback(identity, error, force=True, process_id=process_id)
                try:
                    document = validate_offsets(config_json(read_limited(path, DOWNLOAD_MAX_BYTES)))
                except (OSError, ValueError):
                    return self._fallback(identity, error, process_id=process_id)
                if document['source'] != source or document['version'] != version:
                    return self._fallback(identity, error, process_id=process_id)
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            self._cached[key] = document
            self._at[key] = time.monotonic()
            self._failures.pop(key, None)
            self._status(state='ready', message='Offsets ready', source=source, count=len(document['flags']))
            self.revision += 1
            return copy_offsets(document)

    def set_url(self, url):
        url = normalize_offset_url(url)
        with self._lock:
            if url != self.url:
                self.url = url
                self._cached.clear()
                self._at.clear()
                self._failures.clear()
                self.revision += 1
                self._status(state='resolving', message='Resolving Roblox offsets', source=self.source, count=0)

    def save_dump(self, document):
        validate_offsets(document)
        identity = document.get('identity')
        if document.get('source') != 'local' or not identity:
            raise ValueError('Missing dump identity')
        if len(json.dumps(document, separators=(',', ':'), ensure_ascii=False).encode('utf-8')) > DOWNLOAD_MAX_BYTES:
            raise ValueError('Offsets dump too large')
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
        with self._lock:
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            path = self.directory / (key + '.json')
            lines = ['#pragma once', '#include <cstdint>', 'namespace FFlags {']
            lines.extend((f'    inline constexpr uintptr_t {name}=0x{rva:X};' for name, rva in sorted(document['flags'].items())))
            lines.append('}')
            self.directory.mkdir(parents=True, exist_ok=True)
            header = path.with_suffix('.hpp')
            temporary = header.with_suffix('.hpp.tmp')
            try:
                temporary.write_text('\n'.join(lines) + '\n', encoding='utf-8')
                temporary.replace(header)
            finally:
                temporary.unlink(missing_ok=True)
            atomic_json(path, document, indent=None)
            atomic_json(self.directory / 'latest.json', document, indent=None)
            self.revision += 1
            return str(path)

class EDumper:

    def __init__(self, process, cancel=None, progress=None, timeout=90):
        self.process = process
        self.cancel = cancel or threading.Event()
        self.progress = progress or (lambda message: None)
        self.deadline = time.monotonic() + timeout
        self.pages = OrderedDict()
        self.nodes = 0

    def check(self):
        if self.cancel.is_set():
            raise RuntimeError('Dump cancelled')
        if time.monotonic() > self.deadline:
            raise TimeoutError('Dump timed out')
        if not self.process.alive():
            raise RuntimeError('Roblox closed during dump')

    @staticmethod
    def pointer(value):
        return 65536 <= value < 140737488355328 and value % 8 == 0

    def read(self, address, size):
        if not 65536 <= address < 140737488355328 or not 0 < size <= 65536:
            return None
        page = address & ~4095
        offset = address - page
        if offset + size > 4096:
            return self.process.read(address, size)
        if page not in self.pages:
            self.pages[page] = self.process.read(page, 4096)
            if len(self.pages) > 256:
                self.pages.popitem(last=False)
        data = self.pages[page]
        if data is None:
            return self.process.read(address, size)
        return data[offset:offset + size]

    def u64(self, address):
        raw = self.read(address, 8)
        return struct.unpack('<Q', raw)[0] if raw and len(raw) == 8 else 0

    def name(self, address):
        raw = self.read(address, 32)
        if not raw or len(raw) != 32:
            return ''
        size, capacity = struct.unpack_from('<QQ', raw, 16)
        if not 1 <= size <= 160 or capacity < size or capacity > 4096:
            return ''
        if capacity < 16:
            data = raw[:size]
        else:
            pointer = struct.unpack_from('<Q', raw)[0]
            data = self.read(pointer, size) if self.pointer(pointer) else None
        try:
            value = data.decode('ascii') if data else ''
        except UnicodeDecodeError:
            return ''
        return value if NAME_RE.fullmatch(value) else ''

    def walk(self, head, limit=100000):
        seen = {head}
        current = self.u64(head)
        for index in range(limit):
            if current == head:
                return
            if not self.pointer(current) or current in seen:
                raise ValueError('Corrupt FFlag list')
            if index % 128 == 0:
                self.check()
            seen.add(current)
            yield current
            current = self.u64(current)
        raise ValueError('FFlag list exceeds limit')

    def infer_layout(self, head):
        samples = []
        for node in self.walk(head, 100000):
            name = self.name(node + 16)
            if name:
                samples.append((node, name))
            if len(samples) >= 16:
                break
        if len(samples) < 4:
            return None
        candidates = []
        for to_flag in range(32, 88, 8):
            self.check()
            for to_value in range(0, 256, 8):
                addresses = []
                for node, _ in samples:
                    descriptor = self.u64(node + to_flag)
                    address = self.u64(descriptor + to_value) if self.pointer(descriptor) else 0
                    if self.process.is_data_address(address, 4):
                        addresses.append(address)
                score = len(set(addresses))
                if score >= max(4, len(samples) * 3 // 4):
                    candidates.append((score, to_flag, to_value, tuple(addresses)))
        candidates.sort(key=lambda item: item[0], reverse=True)
        if not candidates:
            return None
        best = candidates[0]
        if any((item[0] == best[0] and item[3] != best[3] for item in candidates[1:])):
            return None
        return (best[1], best[2])

    def locate(self, hints=None):
        sections = [section for section in self.process.sections if section['writable'] and (not section['executable'])]
        hint = (hints or {}).get('Pointer', 0)
        if 4096 <= hint < self.process.image_size:
            candidates = [(hint, 8)]
        else:
            candidates = []
        candidates.extend(((section['rva'], section['size']) for section in sections))
        scanned = 0
        checked = set()
        for rva, length in candidates:
            for offset in range(0, length, 65536):
                self.check()
                amount = min(65536, length - offset)
                scanned += amount
                if scanned > 256 * 1024 * 1024:
                    raise ValueError('Dump scan limit reached')
                raw = self.process.read(self.process.base_address + rva + offset, amount)
                if not raw:
                    continue
                for index in range(0, len(raw) - 7, 8):
                    if index % 2048 == 0:
                        self.check()
                    pointer = struct.unpack_from('<Q', raw, index)[0]
                    if not self.pointer(pointer) or pointer in checked:
                        continue
                    checked.add(pointer)
                    if len(checked) > 1000000:
                        raise ValueError('Dump candidate limit reached')
                    marker = self.u64(pointer)
                    if marker != 1065353216:
                        continue
                    head = self.u64(pointer + 8)
                    if not self.pointer(head):
                        continue
                    try:
                        layout = self.infer_layout(head)
                    except ValueError:
                        continue
                    if layout:
                        return (rva + offset + index, head, layout)
                self.progress(f'Scanning container · {scanned // 1048576} MiB')
        raise ValueError('FFlag container unavailable')

    def dump(self, hints=None):
        pointer, head, (to_flag, to_value) = self.locate(hints)
        self.progress('Reading FFlags')
        flags = {}
        for node in self.walk(head):
            name = self.name(node + 16)
            descriptor = self.u64(node + to_flag)
            address = self.u64(descriptor + to_value) if self.pointer(descriptor) else 0
            if name and self.process.is_data_address(address, 1):
                rva = address - self.process.base_address
                if name in flags and flags[name] != rva:
                    raise ValueError('Ambiguous flag addresses')
                flags[name] = rva
        if len(flags) < 4:
            raise ValueError('Incomplete offsets dump')
        self.check()
        return validate_offsets({'schema': 1, 'source': 'local', 'version': self.process.identity.get('version', ''), 'identity': self.process.identity, 'created': time.time(), 'flags': flags, 'layout': {'Pointer': pointer, 'ToFlag': to_flag, 'ToValue': to_value}})

def config_path(value):
    if not isinstance(value, str) or len(value) > 240 or (not re.fullmatch('configs/(?:[A-Za-z0-9][A-Za-z0-9_.-]*/)*[A-Za-z0-9][A-Za-z0-9_.-]*\\.json', value)) or any((part.endswith('.') for part in value.split('/'))):
        raise ValueError('Invalid config path')
    return PurePosixPath(value)

def read_limited(path, limit):
    content = bytearray()
    with Path(path).open('rb') as stream:
        while len(content) <= limit:
            chunk = stream.read(min(65536, limit + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
    if len(content) > limit:
        raise ValueError('File too large')
    return bytes(content)

def config_json(content):

    def unique_object(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError('Duplicate config key')
        return data

    def reject_constant(value):
        raise ValueError('Non-finite config number')
    try:
        return json.loads(content, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except RecursionError as error:
        raise ValueError('Config nested too deeply') from error

def validate_manifest(data):
    if not isinstance(data, dict) or type(data.get('schema')) is not int or data['schema'] != 1:
        raise ValueError('Invalid config manifest')
    presets = str(config_path(data.get('presets')))
    packs = data.get('packs', [])
    if not isinstance(packs, list) or len(packs) > 100:
        raise ValueError('Invalid community packs')
    seen = set()
    validated = []
    for pack in packs:
        if not isinstance(pack, dict):
            raise ValueError('Invalid community pack')
        identifier = pack.get('id')
        if not isinstance(identifier, str) or not re.fullmatch('[a-z0-9-]{1,64}', identifier) or identifier in seen:
            raise ValueError('Invalid community pack')
        seen.add(identifier)
        path = str(config_path(pack.get('file')))
        if path == presets:
            raise ValueError('Pack points to presets')
        name, description = (pack.get('name'), pack.get('description', ''))
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError('Invalid pack name')
        if not isinstance(description, str) or len(description) > 400:
            raise ValueError('Invalid pack description')
        name.encode('utf-8')
        description.encode('utf-8')
        validated.append({'id': identifier, 'name': name, 'description': description, 'file': path})
    return {'schema': 1, 'presets': presets, 'packs': validated}

class RepositoryConfigs:

    def __init__(self, resources, directory, get=None):
        self.resources = Path(resources)
        self.directory = Path(directory) / 'repository'
        self.get = get
        self.branch = 'main'
        self.cancel = threading.Event()

    def bundled(self, name):
        path = self.resources / str(config_path(name))
        return config_json(read_limited(path, DOWNLOAD_MAX_BYTES))

    @staticmethod
    def _paths(manifest):
        return dict.fromkeys([manifest['presets'], *(pack['file'] for pack in manifest['packs'])])

    def _snapshot(self, manifest, files, validate):
        if not isinstance(files, dict) or files.keys() != self._paths(manifest).keys():
            raise ValueError('Incomplete config snapshot')
        for name, value in files.items():
            validate(name, value, is_presets=name == manifest['presets'])
        return {'manifest': manifest, 'files': files}

    def refresh(self, validate):
        last_error = None
        deadline = time.monotonic() + 30
        for branch in ('main', 'master'):
            try:
                if self.cancel.is_set():
                    raise ValueError('Config refresh cancelled')
                content = download(f'{RAW_ROOT}/{branch}/configs/manifest.json', self.get, self.cancel, deadline=deadline)
                manifest = validate_manifest(config_json(content))
                files, total_bytes = ({}, len(content))
                for name in self._paths(manifest):
                    if self.cancel.is_set():
                        raise ValueError('Config refresh cancelled')
                    content = download(f'{RAW_ROOT}/{branch}/{name}', self.get, self.cancel, deadline=deadline, limit=DOWNLOAD_MAX_BYTES - total_bytes)
                    total_bytes += len(content)
                    files[name] = config_json(content)
                result = self._snapshot(manifest, files, validate)
                if self.cancel.is_set():
                    raise ValueError('Config refresh cancelled')
                if time.monotonic() >= deadline:
                    raise TimeoutError('Config refresh timed out')
                atomic_json(self.directory / 'snapshot.json', result, indent=None)
                self.branch = branch
                return result
            except (requests.RequestException, ValueError, OSError, RuntimeError) as error:
                last_error = error
                if self.cancel.is_set() or time.monotonic() >= deadline:
                    break
        raise ValueError('Repository configs unavailable') from last_error

    def load_bundled(self, validate):
        manifest = validate_manifest(self.bundled('configs/manifest.json'))
        files = {name: self.bundled(name) for name in self._paths(manifest)}
        return self._snapshot(manifest, files, validate)

    def load(self, validate):
        path = self.directory / 'snapshot.json'
        try:
            snapshot = config_json(read_limited(path, DOWNLOAD_MAX_BYTES * 2))
            if not isinstance(snapshot, dict):
                raise ValueError('Invalid config snapshot')
            manifest = validate_manifest(snapshot.get('manifest'))
            return self._snapshot(manifest, snapshot.get('files'), validate)
        except (ValueError, TypeError, OSError):
            return self.load_bundled(validate)

class PrefixCatalog:
    URL = 'https://raw.githubusercontent.com/MaximumADHD/Roblox-Client-Tracker/roblox/FVariables.txt'

    def __init__(self, resources, directory, get=None):
        self.path = Path(directory) / 'prefixes.json'
        self.get = get
        self._lock = threading.Lock()
        self.cancel = threading.Event()
        self.mapping = {}
        self.revision = 0
        self._at = 0
        try:
            bundled = config_json(read_limited(Path(resources) / 'configs' / 'prefixes.json', DOWNLOAD_MAX_BYTES))
            if self._valid(bundled):
                self.mapping = bundled
        except (OSError, ValueError, TypeError):
            pass
        self._bundled = self.mapping.copy()
        try:
            document = config_json(read_limited(self.path, DOWNLOAD_MAX_BYTES))
            if isinstance(document, dict) and self._valid(document.get('prefixes')):
                self.mapping.update(document['prefixes'])
                ambiguous = document.get('ambiguous', [])
                if isinstance(ambiguous, list):
                    for clean in ambiguous:
                        if isinstance(clean, str):
                            self.mapping.pop(clean, None)
                created = document.get('created')
                if type(created) in (int, float) and 0 < created <= time.time():
                    self._at = created
        except (OSError, ValueError, TypeError):
            pass

    @staticmethod
    def _valid(mapping):
        return isinstance(mapping, dict) and len(mapping) <= MAX_OFFSETS and all((isinstance(name, str) and NAME_RE.fullmatch(name) and (prefix in SOURCE_PREFIXES) for name, prefix in mapping.items()))

    def refresh(self, force=False):
        with self._lock:
            if self.cancel.is_set() or (not force and time.time() - self._at < 86400):
                return self.mapping
            raw = download(self.URL, self.get, self.cancel).decode('utf-8-sig')
            mapping, ambiguous = ({}, set())
            for full in re.findall('^\\[C\\+\\+\\][ \\t]+(D?F(?:Flag|Int|Float|String|Log)[A-Za-z0-9_]+)[ \\t]*\\r?$', raw, re.M):
                clean = source_clean_name(full)
                prefix = full[:-len(clean)]
                if clean in mapping and mapping[clean] != prefix:
                    ambiguous.add(clean)
                mapping[clean] = prefix
            for clean in ambiguous:
                mapping.pop(clean, None)
            if not self._valid(mapping) or len(mapping) < 100:
                raise ValueError('Prefix catalog unavailable')
            if self.cancel.is_set():
                return self.mapping
            known = {**self._bundled, **mapping}
            for clean in ambiguous:
                known.pop(clean, None)
            atomic_json(self.path, {'created': time.time(), 'prefixes': mapping, 'ambiguous': sorted(ambiguous)})
            if known != self.mapping:
                self.mapping = known
                self.revision += 1
            self._at = time.time()
            return self.mapping
THEME_COLORS = {'purple': '#b09bc9', 'dark': '#bfc0c5', 'midnight': '#a3b3cb', 'ocean': '#8ab7c7', 'forest': '#a0bea6', 'rose': '#c5a0b2', 'amber': '#c6b08b'}
THEMES = tuple(THEME_COLORS)
IMPORT_MAX_DOCUMENTS = 32
GLOBAL_SETTINGS_MAX_BYTES = 4 * 1024 * 1024
GLOBAL_EDITABLE_TYPES = frozenset(('bool', 'int', 'int64', 'float', 'double', 'string', 'token'))
GLOBAL_ADD_TYPES = ('bool', 'int', 'float', 'string', 'token')
GLOBAL_NAME_RE = re.compile('[A-Za-z_][A-Za-z0-9_]{0,127}\\Z')
GLOBAL_OWNER_RE = re.compile('[A-Za-z_][A-Za-z0-9_]{0,127}\\Z')

def normalize_documents(documents, byte_limit):
    if not isinstance(documents, list) or not 1 <= len(documents) <= IMPORT_MAX_DOCUMENTS:
        raise ValueError('Invalid JSON import')
    normalized = []
    total = 0
    for document in documents:
        if not isinstance(document, dict):
            raise ValueError('Invalid JSON import')
        name = document.get('name')
        content = document.get('content')
        if not isinstance(name, str) or not name or len(name) > 255:
            raise ValueError('Invalid JSON filename')
        if '/' in name or '\\' in name or not name.lower().endswith(('.json', '.txt')):
            raise ValueError('JSON or TXT files required')
        if not isinstance(content, str):
            raise ValueError('Invalid JSON content')
        size = len(content.encode('utf-8'))
        total += size
        if size > byte_limit or total > byte_limit:
            raise ValueError('JSON too large')
        normalized.append({'name': name, 'content': content})
    return normalized

def local_tag(value):
    return value.rsplit('}', 1)[-1] if isinstance(value, str) else ''

def normalize_value(kind, value):
    text = str(value)
    try:
        size = len(text.encode('utf-8'))
    except UnicodeError:
        raise ValueError('Invalid setting text') from None
    if size > 4096:
        raise ValueError('Setting value too large')
    if any(ord(character) < 32 and character not in '\t\n\r' or ord(character) in (65534, 65535) for character in text):
        raise ValueError('Invalid XML characters')
    if kind == 'bool':
        lowered = text.strip().lower()
        if lowered not in ('true', 'false', '1', '0'):
            raise ValueError('Use true or false')
        return 'true' if lowered in ('true', '1') else 'false'
    if kind in ('int', 'int64', 'token'):
        try:
            number = int(text.strip())
        except ValueError:
            raise ValueError('Invalid integer') from None
        bits = 64 if kind == 'int64' else 32
        if not -(1 << (bits - 1)) <= number < 1 << (bits - 1):
            raise ValueError('Integer out of range')
        if kind == 'token' and number < 0:
            raise ValueError('Invalid token')
        return str(number)
    if kind in ('float', 'double'):
        try:
            number = float(text.strip())
        except ValueError:
            raise ValueError('Invalid number') from None
        if not math.isfinite(number):
            raise ValueError('Invalid number')
        if kind == 'float':
            try:
                struct.pack('<f', number)
            except (OverflowError, struct.error):
                raise ValueError('Float out of range') from None
        return repr(number)
    if kind == 'string':
        return text
    raise ValueError('Unsupported setting type')

class GlobalSettingsStore:

    def __init__(self, path=None, localappdata=None):
        base = Path(localappdata or os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))
        self.directory = base / 'Roblox'
        self.path = Path(path) if path else self.directory / 'GlobalBasicSettings_13.xml'
        self.explicit = path is not None
        self.lock = threading.RLock()

    def _resolve(self):
        if self.path.exists() or self.explicit:
            return self.path
        candidates = sorted(self.directory.glob('GlobalBasicSettings_*.xml'), key=lambda item: item.stat().st_mtime, reverse=True)
        if candidates:
            self.path = candidates[0]
        return self.path

    def _tree(self):
        path = self._resolve()
        if not path.is_file():
            raise FileNotFoundError('GlobalSettings file missing')
        if path.stat().st_size > GLOBAL_SETTINGS_MAX_BYTES:
            raise ValueError('GlobalSettings too large')
        content = read_limited(path, GLOBAL_SETTINGS_MAX_BYTES)
        upper = content.upper().replace(b'\x00', b'')
        if b'<!DOCTYPE' in upper or b'<!ENTITY' in upper:
            raise ValueError('Unsafe GlobalSettings XML')
        try:
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            root = ET.fromstring(content, parser=parser)
        except ET.ParseError as error:
            raise ValueError('Invalid GlobalSettings XML') from error
        if local_tag(root.tag) != 'roblox':
            raise ValueError('Invalid GlobalSettings root')
        self.expected = hashlib.sha256(content).digest()
        return path, root

    @staticmethod
    def _properties(item):
        return next((child for child in item if local_tag(child.tag) == 'Properties'), None)

    @staticmethod
    def _items(root):
        return [item for item in root.iter() if local_tag(item.tag) == 'Item']

    def snapshot(self):
        with self.lock:
            path = self._resolve()
            if not path.is_file():
                return {'path': str(path), 'exists': False, 'items': [], 'owners': [], 'error': 'GlobalSettings file missing'}
            path, root = self._tree()
            entries = []
            owners = set()
            for item in self._items(root):
                owner = item.get('class', '')
                properties = self._properties(item)
                if not owner or properties is None:
                    continue
                owners.add(owner)
                for element in properties:
                    name = element.get('name', '')
                    kind = local_tag(element.tag)
                    editable = bool(name and kind in GLOBAL_EDITABLE_TYPES and not list(element))
                    if editable:
                        entries.append({'owner': owner, 'name': name, 'type': kind, 'value': element.text or ''})
            entries.sort(key=lambda entry: (entry['owner'].casefold(), entry['name'].casefold()))
            return {'path': str(path), 'exists': True, 'items': entries, 'owners': sorted(owners, key=str.casefold), 'types': list(GLOBAL_ADD_TYPES), 'error': ''}

    def _owner(self, root, owner):
        for item in self._items(root):
            if item.get('class') == owner:
                properties = self._properties(item)
                if properties is not None:
                    return properties
        raise ValueError('Setting owner not found')

    def _write(self, path, root):
        if hashlib.sha256(read_limited(path, GLOBAL_SETTINGS_MAX_BYTES)).digest() != self.expected:
            raise ValueError('GlobalSettings changed; refresh first')
        content = ET.tostring(root, encoding='utf-8', xml_declaration=True) + b'\n'
        if len(content) > GLOBAL_SETTINGS_MAX_BYTES:
            raise ValueError('GlobalSettings too large')
        backup = path.with_name(path.stem + '.syntax-backup' + path.suffix)
        if not backup.exists():
            shutil.copy2(path, backup)
        temporary = path.with_suffix(path.suffix + '.tmp')
        try:
            with temporary.open('wb') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            shutil.copymode(path, temporary)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def set_value(self, owner, name, kind, value, create=False):
        owner = str(owner).strip()
        name = str(name).strip()
        kind = str(kind).strip()
        if not GLOBAL_OWNER_RE.fullmatch(owner):
            raise ValueError('Invalid setting owner')
        if not GLOBAL_NAME_RE.fullmatch(name):
            raise ValueError('Invalid setting name')
        with self.lock:
            path, root = self._tree()
            properties = self._owner(root, owner)
            current = next((element for element in properties if element.get('name') == name), None)
            if create:
                if current is not None:
                    raise ValueError('Setting already exists')
                if kind not in GLOBAL_ADD_TYPES:
                    raise ValueError('Unsupported setting type')
                current = ET.Element(kind, {'name': name})
                properties.append(current)
            elif current is None:
                raise ValueError('Setting not found')
            actual = local_tag(current.tag)
            if actual != kind or actual not in GLOBAL_EDITABLE_TYPES or list(current):
                raise ValueError('Setting type mismatch')
            current.text = normalize_value(actual, value)
            self._write(path, root)
            return self.snapshot()

    def delete_value(self, owner, name):
        owner = str(owner).strip()
        name = str(name).strip()
        if not GLOBAL_OWNER_RE.fullmatch(owner) or not GLOBAL_NAME_RE.fullmatch(name):
            raise ValueError('Invalid setting name')
        with self.lock:
            path, root = self._tree()
            properties = self._owner(root, owner)
            current = next((element for element in properties if element.get('name') == name), None)
            if current is None:
                raise ValueError('Setting not found')
            properties.remove(current)
            self._write(path, root)
            return self.snapshot()
EXTERNAL_COLORS = {'purple': (176, 155, 201), 'dark': (191, 192, 197), 'midnight': (163, 179, 203), 'ocean': (138, 183, 199), 'forest': (160, 190, 166), 'rose': (197, 160, 178), 'amber': (198, 176, 139)}
EXTERNAL_DEFAULTS = {
    'schema': 3, 'enabled': False, 'acknowledged': False, 'theme': 'purple', 'opacity': 1.0,
    'background_opacity': 0.5, 'stream_proof': False,
    'position': [40, 120], 'size': [610, 660], 'menu_key': 45, 'fps': 60,
    'ignored': [],
    'esp': {'enabled': True, 'boxes': 'corner', 'skeleton': True, 'names': True,
            'health': True, 'distance': True, 'tools': False, 'tracers': False,
            'fill': False, 'offscreen': True, 'radar': False, 'radar_range': 250.0,
            'team_check': False, 'team_color': False, 'visible_only': False,
            'npcs': False, 'max_distance': 5000.0, 'thickness': 1.4,
            'color': [176, 155, 201, 240], 'fill_alpha': 35},
    'aim': {'enabled': False, 'mode': 'mouse', 'key': 2, 'key_mode': 'hold',
            'part': 'Head', 'priority': 'cursor', 'fov': 160.0, 'show_fov': True,
            'center': 'cursor', 'smooth_x': 12.0, 'smooth_y': 12.0,
            'sensitivity': 1.0, 'prediction': False, 'lead_x': 0.12, 'lead_y': 0.08,
            'projectile_speed': 0.0, 'drop': 0.0, 'sticky': True,
            'team_check': True, 'wall_check': False, 'forcefield_check': True,
            'min_health': 1.0, 'max_distance': 2000.0},
    'trigger': {'enabled': False, 'key': 5, 'key_mode': 'hold', 'delay': 0.12,
                'interval': 0.15, 'head_only': False, 'team_check': True,
                'wall_check': False, 'forcefield_check': True, 'max_distance': 1000.0},
    'world': {'writes': True, 'speed_enabled': False, 'speed': 32.0,
                'jump_enabled': False, 'jump': 75.0, 'gravity_enabled': False,
                'gravity': 120.0, 'fov_enabled': False, 'fov': 90.0,
                'fullbright': False, 'fog_disabled': False, 'time_enabled': False,
                'time': 12.0, 'noclip': False, 'fly': False, 'fly_speed': 60.0,
                'hitbox': False, 'hitbox_size': 6.0},
}
EXTERNAL_CHOICES = {'theme': THEMES, 'esp.boxes': ('off', 'corner', '2d', '3d'),
    'aim.mode': ('mouse', 'camera'), 'aim.key_mode': ('hold', 'toggle'),
    'aim.part': ('Head', 'Torso', 'Root', 'Closest'),
    'aim.priority': ('cursor', 'distance', 'health', 'selected'),
    'aim.center': ('cursor', 'screen'), 'trigger.key_mode': ('hold', 'toggle')}
EXTERNAL_CHOICE_LABELS = {'theme': {name: name.title() for name in THEMES},
    'esp.boxes': {'off': 'Off', 'corner': 'Corners', '2d': '2D', '3d': '3D'},
    'aim.mode': {'mouse': 'Mouse', 'camera': 'Camera'},
    'aim.key_mode': {'hold': 'Hold', 'toggle': 'Toggle'},
    'trigger.key_mode': {'hold': 'Hold', 'toggle': 'Toggle'},
    'aim.part': {'Head': 'Head', 'Torso': 'Torso', 'Root': 'Root', 'Closest': 'Closest body part'},
    'aim.priority': {'cursor': 'Closest to cursor', 'distance': 'Nearest player',
        'health': 'Lowest health', 'selected': 'Selected player'},
    'aim.center': {'cursor': 'Cursor', 'screen': 'Screen center'}}
EXTERNAL_RANGES = {'opacity': (0.5, 1.0), 'background_opacity': (0.0, 1.0), 'menu_key': (1, 255), 'fps': (20, 144),
    'esp.radar_range': (25, 2000), 'esp.max_distance': (25, 20000),
    'esp.thickness': (0.5, 4.0), 'esp.fill_alpha': (5, 150), 'aim.key': (1, 255),
    'aim.fov': (5, 1500), 'aim.smooth_x': (1, 100), 'aim.smooth_y': (1, 100),
    'aim.sensitivity': (0.05, 5), 'aim.lead_x': (0, 2), 'aim.lead_y': (0, 2),
    'aim.projectile_speed': (0, 100000), 'aim.drop': (0, 1000),
    'aim.min_health': (0, 100000), 'aim.max_distance': (25, 20000),
    'trigger.key': (1, 255), 'trigger.delay': (0, 2), 'trigger.interval': (0.05, 2),
    'trigger.max_distance': (25, 20000), 'world.speed': (1, 250), 'world.jump': (1, 300),
    'world.gravity': (0, 1000), 'world.fov': (20, 120), 'world.time': (0, 24),
    'world.fly_speed': (1, 300), 'world.hitbox_size': (1, 20)}
EXTERNAL_SOURCES = (
    ('External Base', 'Bounded player cache'), ('Ancient', 'Projection and target filters'),
    ('Axiom X', 'Explorer and player tools'), ('BareBones', 'Companion layout'),
    ('CHARM', 'Part selection and prediction'), ('crime.cc', 'Feature inventory only'),
    ('davidhook', 'Movement and explorer patterns'), ('Executor UIs', 'Layout reference only'),
    ('External Executor', 'Inspection only; no execution'), ('Ford', 'Validated DataModel traversal'),
    ('Layuh', 'Mouse and camera aiming'), ('maple', 'Geometry and ballistic prediction'),
    ('memorysense', 'Trigger timing and filtering'), ('Roblox Decryptor', 'Inspection only; no decryption'),
    ('tea v4', 'Inspection only; no execution'), ('zenV2', 'Snapshots and DEX icons'),
    ('Roblox External C#', 'Window-relative projection'), ('robloxExternal', 'ESP and movement patterns'),
    ('TouchInterest', 'Inspection only; requires Luau'),
)
EXTERNAL_OFFSET_URL = 'https://vacapi.blockyai.codes/offsets.hpp'
EXTERNAL_PROFILE_FIELDS = {
    'Instance': ('Name', 'NameContainer', 'Parent', 'ClassDescriptor', 'ClassName', 'ChildrenStart', 'ChildrenEnd'),
    'FakeDataModel': ('Pointer', 'RealDataModel'),
    'VisualEngine': ('Pointer', 'FakeDataModel', 'ViewMatrix', 'Dimensions'),
    'DataModel': ('Workspace', 'GameLoaded', 'PlaceId', 'GameId', 'CreatorId', 'JobId'),
    'Player': ('LocalPlayer', 'ModelInstance', 'DisplayName', 'Team', 'UserId'),
    'Humanoid': ('Health', 'MaxHealth', 'Walkspeed', 'JumpPower', 'JumpHeight', 'HipHeight', 'UseJumpPower', 'RigType'),
    'BasePart': ('Primitive', 'Transparency'),
    'Primitive': ('Rotation', 'Position', 'Size', 'AssemblyLinearVelocity', 'Flags'),
    'PrimitiveFlags': ('Anchored', 'CanCollide', 'CanQuery'),
    'Camera': ('Position', 'Rotation', 'FieldOfView', 'CameraSubject'),
    'Workspace': ('CurrentCamera', 'World'), 'World': ('Gravity',),
    'Lighting': ('Brightness', 'ClockTime', 'FogStart', 'FogEnd', 'GlobalShadows', 'Ambient', 'OutdoorAmbient'),
    'Value': ('Value',), 'TaskScheduler': ('Pointer', 'JobStart', 'JobEnd', 'JobName'),
    'RenderJob': ('FakeDataModel', 'RealDataModel'),
}
_USER = None
_KERNEL = None
VIEWPORT_TITLE = 'External'

def external_ui_schema():
    groups = (
        ('visuals', '', 'Visuals', (('esp.enabled', 'Enable ESP'),)),
        ('visuals', '', 'Player visuals', (('esp.boxes', 'Boxes'), ('esp.skeleton', 'Skeletons'), ('esp.names', 'Player names'),
            ('esp.health', 'Health bars'), ('esp.distance', 'Distance'), ('esp.tools', 'Equipped tools'), ('esp.tracers', 'Tracers'),
            ('esp.fill', 'Translucent fill'), ('esp.offscreen', 'Offscreen arrows'), ('esp.thickness', 'Line thickness'),
            ('esp.fill_alpha', 'Fill opacity'), ('esp.color', 'ESP color'))),
        ('visuals', '', 'Filters and radar', (('esp.team_check', 'Hide teammates'), ('esp.team_color', 'Team colors'),
            ('esp.visible_only', 'Visible players only'), ('esp.npcs', 'Include NPCs'), ('esp.radar', 'Radar'),
            ('esp.max_distance', 'Maximum distance'), ('esp.radar_range', 'Radar range'))),
        ('combat', 'aim', 'Aim', (('aim.enabled', 'Enable aimbot'), ('aim.mode', 'Method'), ('aim.key', 'Activation'),
            ('aim.key_mode', 'Key mode'), ('aim.part', 'Target part'), ('aim.priority', 'Priority'), ('aim.center', 'FOV center'),
            ('aim.fov', 'FOV radius'), ('aim.show_fov', 'Draw FOV'), ('aim.smooth_x', 'Horizontal smoothing'),
            ('aim.smooth_y', 'Vertical smoothing'), ('aim.sensitivity', 'Mouse sensitivity'), ('aim.sticky', 'Keep the same target'))),
        ('combat', 'aim', 'Target checks', (('aim.team_check', 'Skip teammates'), ('aim.wall_check', 'Skip hidden players'),
            ('aim.forcefield_check', 'Skip protected players'), ('aim.min_health', 'Minimum health'), ('aim.max_distance', 'Maximum distance'))),
        ('combat', 'aim', 'Prediction', (('aim.prediction', 'Velocity prediction'), ('aim.lead_x', 'Horizontal lead (seconds)'),
            ('aim.lead_y', 'Vertical lead (seconds)'), ('aim.projectile_speed', 'Projectile speed'), ('aim.drop', 'Projectile gravity'))),
        ('combat', 'trigger', 'Trigger', (('trigger.enabled', 'Enable triggerbot'), ('trigger.key', 'Activation'),
            ('trigger.key_mode', 'Key mode'), ('trigger.delay', 'Delay before firing (seconds)'), ('trigger.interval', 'Time between shots (seconds)'),
            ('trigger.head_only', 'Head only'), ('trigger.team_check', 'Skip teammates'), ('trigger.wall_check', 'Skip hidden players'),
            ('trigger.forcefield_check', 'Skip protected players'), ('trigger.max_distance', 'Maximum distance'))),
        ('world', '', 'Movement', (('world.speed_enabled', 'Custom walk speed'), ('world.speed', 'Walk speed'),
            ('world.jump_enabled', 'Custom jump'), ('world.jump', 'Jump power/height'), ('world.noclip', 'Noclip'),
            ('world.fly', 'Fly with WASD'), ('world.fly_speed', 'Fly speed'))),
        ('world', '', 'Camera and environment', (('world.fov_enabled', 'Custom camera FOV'), ('world.fov', 'Camera FOV'),
            ('world.gravity_enabled', 'Custom gravity'), ('world.gravity', 'Gravity'), ('world.fullbright', 'Fullbright'),
            ('world.fog_disabled', 'Remove fog'), ('world.time_enabled', 'Custom time of day'), ('world.time', 'Time of day'))),
        ('world', '', 'Hitboxes', (('world.hitbox', 'Larger enemy hitboxes'), ('world.hitbox_size', 'Hitbox size'))),
        ('settings', '', 'Settings', (('theme', 'Theme'), ('opacity', 'Window opacity'), ('background_opacity', 'Background opacity'),
            ('fps', 'Overlay FPS'), ('menu_key', 'Menu shortcut'))),
    )
    result = []
    for tab, pane, title, fields in groups:
        controls = []
        for field, label in fields:
            group, separator, name = field.partition('.')
            value = EXTERNAL_DEFAULTS[group][name] if separator else EXTERNAL_DEFAULTS[group]
            kind = 'key' if field == 'menu_key' or field.endswith('.key') else 'bool' if type(value) is bool else 'choice' if field in EXTERNAL_CHOICES else 'color' if field == 'esp.color' else 'number'
            item = {'field': field, 'label': label, 'kind': kind}
            if field in EXTERNAL_RANGES:
                item.update(minimum=EXTERNAL_RANGES[field][0], maximum=EXTERNAL_RANGES[field][1], step=1 if type(value) is int else 0.01)
            if field in EXTERNAL_CHOICES:
                labels = EXTERNAL_CHOICE_LABELS.get(field, {})
                item['choices'] = [{'value': value, 'label': labels.get(value, value)} for value in EXTERNAL_CHOICES[field]]
            controls.append(item)
        result.append({'tab': tab, 'pane': pane, 'title': title, 'controls': controls})
    return result

def default_external_settings():
    return copy.deepcopy(EXTERNAL_DEFAULTS)

@contextmanager
def external_preferences_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if not path.stat().st_size:
            stream.write(b'0')
            stream.flush()
        if sys.platform == 'win32':
            import msvcrt
            deadline = time.monotonic() + 3
            while True:
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError('External preferences busy') from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

class ExternalSettings:

    def __init__(self, directory):
        self.path = Path(directory) / 'external' / 'settings.json'
        self.lock = threading.RLock()
        self._cached = None
        self._cached_signature = None

    @staticmethod
    def _validated(raw):
        data = default_external_settings()
        if not isinstance(raw, dict):
            return data

        def merge(target, incoming, prefix=''):
            for key, default in tuple(target.items()):
                value = incoming.get(key, default)
                field = prefix + key
                if isinstance(default, dict):
                    if isinstance(value, dict):
                        merge(target[key], value, field + '.')
                elif field in EXTERNAL_CHOICES:
                    if isinstance(value, str) and value in EXTERNAL_CHOICES[field]:
                        target[key] = value
                elif type(default) is bool:
                    if type(value) is bool:
                        target[key] = value
                elif field in EXTERNAL_RANGES:
                    if type(value) in (int, float) and math.isfinite(value):
                        low, high = EXTERNAL_RANGES[field]
                        number = max(low, min(high, value))
                        target[key] = int(number) if type(default) is int else float(number)
        merge(data, raw)
        if type(raw.get('schema', 2)) is int and raw.get('schema', 2) < 3 and raw.get('opacity') == 0.5:
            data['opacity'] = 1.0
        if not data['acknowledged']:
            data['enabled'] = False
        position = raw.get('position')
        if isinstance(position, list) and len(position) == 2 and all(type(item) is int and -32768 <= item <= 32768 for item in position):
            data['position'] = list(position)
        size = raw.get('size')
        if isinstance(size, list) and len(size) == 2 and type(size[0]) is int and type(size[1]) is int and 360 <= size[0] <= 3840 and 300 <= size[1] <= 2160:
            data['size'] = list(size)
        esp = raw.get('esp', {})
        color = esp.get('color') if isinstance(esp, dict) else None
        if isinstance(color, (list, tuple)) and len(color) == 4 and all(type(item) in (int, float) and math.isfinite(item) for item in color):
            data['esp']['color'] = [round(max(0, min(255, item))) for item in color]
        ignored = raw.get('ignored')
        if isinstance(ignored, list):
            data['ignored'] = list(dict.fromkeys(item for item in ignored[:256] if type(item) is int and 0 < item < 1 << 63))[:128]
        return data

    def _signature(self):
        status = self.path.stat()
        return status.st_mtime_ns, status.st_size, status.st_ino, status.st_dev, status.st_ctime_ns

    def read(self):
        with self.lock:
            for attempt in range(3):
                try:
                    signature = self._signature()
                    if self._cached is not None and signature == self._cached_signature:
                        return copy.deepcopy(self._cached)
                    if signature[1] > 65536:
                        raise ValueError('External settings too large')
                    data = self._validated(config_json(read_limited(self.path, 65536).decode('utf-8')))
                    if signature != self._signature():
                        continue
                    self._cached = data
                    self._cached_signature = signature
                    return copy.deepcopy(data)
                except (OSError, ValueError, TypeError):
                    break
            self._cached = None
            self._cached_signature = None
            return default_external_settings()

    def update(self, **values):
        with self.lock, external_preferences_lock(self.path.with_suffix('.lock')):
            self._cached = None
            self._cached_signature = None
            data = self.read()
            previous = copy.deepcopy(data)
            for key, value in values.items():
                if isinstance(data.get(key), dict) and isinstance(value, dict):
                    data[key].update(value)
                else:
                    data[key] = value
            data = self._validated(data)
            if data == previous and self.path.is_file():
                return data
            self._cached = None
            self._cached_signature = None
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.json.tmp')
            try:
                with temporary.open('w', encoding='utf-8') as stream:
                    json.dump(data, stream, indent=2, allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                replace_shared_file(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return data

class ExternalUiChannel:

    def __init__(self, directory, session):
        self.directory = Path(directory) / 'external' / 'interface'
        self.session = session
        self.position = (0, 0)
        self.buttons = 0
        self.remote_at = 0.0
        self.published = 0.0
        self.digest = None
        self.last_frame = None
        self.frame_key = None
        self.pending = deque()
        self.viewer_data = {}
        self.viewer_at = -math.inf
        self.requested_view = None
        self.requested_at = -math.inf
        self.metadata_at = -math.inf
        self.state_key = None
        self.state_at = -math.inf
        self.state_checked = -math.inf
        self.command_at = 0
        self.received_state = None
        self.received_signature = None
        self.received_lock = threading.RLock()
        self.waiting_state = {'state': 'waiting', 'message': 'Waiting for Roblox', 'players': [], 'selected': 0,
            'writes': False, 'explorer': empty_external_explorer(), 'menu_open': False}
        self.waiting_body = json.dumps(self.waiting_state).encode()

    def controls_view(self, active):
        now = time.monotonic()
        view = active, 'controls'
        if view != self.requested_view or now - self.requested_at >= 0.5:
            self.directory.mkdir(parents=True, exist_ok=True)
            atomic_json(self.directory / 'viewer.json', {'session': self.session, 'active': active,
                'kind': 'controls', 'created': time.time()}, indent=None)
            self.requested_view, self.requested_at = view, now
            self.viewer_at = -math.inf

    def publish_state(self, snapshot, menu_open, now=None):
        now = time.monotonic() if now is None else now
        if now - self.state_checked < 0.25:
            return
        self.state_checked = now
        players = [{key: entity.get(key) for key in ('id', 'display', 'name', 'user_id', 'team_name',
            'health', 'max_health', 'distance', 'ignored')} for entity in snapshot.get('entities', ())]
        data = {'state': snapshot.get('state', 'waiting'), 'message': external_status_message(snapshot),
            'version': snapshot.get('version', ''),
            'writes': bool(snapshot.get('writes')), 'players': players, 'selected': snapshot.get('selected', 0),
            'explorer': snapshot.get('explorer') or empty_external_explorer(), 'menu_open': bool(menu_open)}
        key = hashlib.blake2b(json.dumps(data, sort_keys=True, allow_nan=False).encode(), digest_size=16).hexdigest()
        if key != self.state_key or now - self.state_at >= 1:
            atomic_json(self.directory / 'state.json', {'session': self.session, 'created': time.time(),
                'revision': key, 'data': data}, indent=None)
            self.state_at, self.state_key = now, key

    def _read_state(self):
        path = self.directory / 'state.json'

        def signature():
            status = path.stat()
            return str(path), self.session, status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns

        with self.received_lock:
            decoded = None
            for attempt in range(3):
                try:
                    current = signature()
                    if current != self.received_signature:
                        value = config_json(read_limited(path, 4 * 1024 * 1024))
                        if current != signature():
                            continue
                        valid = (isinstance(value, dict) and value.get('session') == self.session
                            and type(value.get('created')) in (int, float) and 0 <= value['created'] <= 1e12
                            and math.isfinite(value['created'])
                            and isinstance(value.get('data'), dict))
                        revision = value.get('revision') if valid else None
                        if not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{32}', revision):
                            valid = False
                        if valid:
                            containers = [value['data']]
                            for depth in range(64):
                                following = []
                                for container in containers:
                                    children = container.values() if type(container) is dict else container
                                    for item in children:
                                        kind = type(item)
                                        if kind is dict or kind is list:
                                            following.append(item)
                                if not following:
                                    break
                                containers = following
                            else:
                                raise ValueError('External state nested too deeply')
                            body = json.dumps(value['data'], sort_keys=True, allow_nan=False).encode()
                            actual = hashlib.blake2b(body, digest_size=16).hexdigest()
                            valid = revision == actual
                        self.received_signature = current
                        self.received_state = {'created': value['created'], 'revision': revision, 'body': body} if valid else None
                        decoded = value['data'] if valid else None
                    value = self.received_state
                    if value is not None and 0 <= time.time() - value['created'] < 5:
                        return value['revision'], value['body'], decoded
                    break
                except (OSError, ValueError, TypeError, RecursionError):
                    self.received_signature = self.received_state = None
                    break
            return 'waiting', self.waiting_body, None

    def state(self):
        with self.received_lock:
            try:
                revision, body, decoded = self._read_state()
                return decoded if decoded is not None else json.loads(body)
            except (ValueError, TypeError, RecursionError):
                self.received_signature = self.received_state = None
                return json.loads(self.waiting_body)

    def send_command(self, action, values):
        pending = self.directory / 'commands'
        pending.mkdir(parents=True, exist_ok=True)
        if sum(1 for path in pending.glob('*.json')) >= 128:
            raise ValueError('External queue is busy')
        self.command_at = max(time.monotonic_ns(), self.command_at + 1)
        atomic_json(pending / (str(self.command_at).zfill(24) + '-' + uuid.uuid4().hex + '.json'),
            {'session': self.session, 'created': time.time(), 'action': action, 'values': values}, indent=None)

    def commands(self):
        result = []
        for path in sorted((self.directory / 'commands').glob('*.json'))[:128]:
            try:
                value = config_json(read_limited(path, 16384))
                if value.get('session') == self.session and 0 <= time.time() - value.get('created', 0) < 5:
                    values = validate_external_action(value.get('action'), value.get('values'))
                    result.append((value['action'], values))
            except (OSError, ValueError, TypeError):
                pass
            finally:
                path.unlink(missing_ok=True)
        return result

    def request(self, revision='', events=None, active=True, viewport=None):
        if type(active) is not bool or events is not None and not isinstance(events, list) or len(events or []) > 64:
            raise ValueError('Invalid interface request')
        if not isinstance(revision, str) or len(revision) > 64:
            raise ValueError('Invalid interface revision')
        if viewport is not None and (not isinstance(viewport, list) or len(viewport) != 2 or
            not all(type(value) is int for value in viewport) or not 360 <= viewport[0] <= 3840 or not 300 <= viewport[1] <= 2160):
            raise ValueError('Invalid interface viewport')
        validated = []
        for event in events or []:
            if not isinstance(event, dict) or event.get('type') not in ('move', 'down', 'up', 'wheel', 'key', 'cancel'):
                raise ValueError('Invalid interface input')
            value = {'type': event['type']}
            for name in ('x', 'y', 'button', 'delta', 'key'):
                if name in event:
                    if type(event[name]) is not int or not -32768 <= event[name] <= 32767:
                        raise ValueError('Invalid interface value')
                    value[name] = event[name]
            if value['type'] in ('down', 'up') and value.get('button') not in (0, 1, 2):
                raise ValueError('Invalid interface button')
            if value['type'] == 'key' and not 1 <= value.get('key', 0) <= 255:
                raise ValueError('Invalid interface key')
            validated.append(value)
        self.directory.mkdir(parents=True, exist_ok=True)
        now = time.monotonic()
        view = active, tuple(viewport) if viewport else None
        if view != self.requested_view or now - self.requested_at >= 0.5:
            atomic_json(self.directory / 'viewer.json', {'session': self.session, 'active': active, 'created': time.time(), 'viewport': viewport}, indent=None)
            self.requested_view, self.requested_at = view, now
        self.viewer_at = -math.inf
        if validated:
            pending = self.directory / 'requests'
            pending.mkdir(exist_ok=True)
            if sum(1 for path in pending.glob('*.json')) >= 128:
                raise ValueError('Interface queue is busy')
            atomic_json(pending / (str(time.monotonic_ns()).zfill(24) + '-' + uuid.uuid4().hex + '.json'),
                {'session': self.session, 'created': time.time(), 'events': validated}, indent=None)
        result = {'ok': True, 'revision': str(revision), 'frame': None}
        try:
            metadata = config_json(read_limited(self.directory / 'frame.json', 4096))
            if metadata.get('session') != self.session or not 0 <= time.time() - metadata.get('created', 0) < 5:
                return result
            key = metadata['revision']
            result.update(revision=key, width=metadata['width'], height=metadata['height'])
            if key != revision:
                if self.frame_key != key:
                    data = read_limited(self.directory / 'frame.png', 16 * 1024 * 1024)
                    self.last_frame = base64.b64encode(data).decode('ascii')
                    self.frame_key = key
                result['frame'] = self.last_frame
        except (OSError, ValueError, TypeError, KeyError):
            pass
        return result

    def viewer(self):
        now = time.monotonic()
        if now - self.viewer_at < 0.05:
            return self.viewer_data
        self.viewer_at = now
        try:
            value = config_json(read_limited(self.directory / 'viewer.json', 4096))
            self.viewer_data = value if isinstance(value, dict) and value.get('session') == self.session and 0 <= time.time() - value.get('created', 0) < 3 else {}
        except (OSError, ValueError, TypeError):
            self.viewer_data = {}
        return self.viewer_data

    def wanted(self):
        value = self.viewer()
        return value.get('active') is True and value.get('kind') != 'controls'

    def inspecting(self):
        return self.viewer().get('active') is True

    def viewport_size(self, fallback):
        value = self.viewer().get('viewport')
        return tuple(value) if isinstance(value, list) and len(value) == 2 and all(type(part) is int for part in value) and 360 <= value[0] <= 3840 and 300 <= value[1] <= 2160 else tuple(fallback)

    def events(self):
        result = []
        for path in sorted((self.directory / 'requests').glob('*.json'))[:128]:
            try:
                value = config_json(read_limited(path, 32768))
                if value.get('session') == self.session and 0 <= time.time() - value.get('created', 0) < 3:
                    result.extend(value.get('events', [])[:64])
            except (OSError, ValueError, TypeError):
                pass
            finally:
                path.unlink(missing_ok=True)
        return result

    def apply(self, native, renderer, interface, size):
        self.pending.extend(self.events())
        if len(self.pending) > 1024:
            self.pending.clear()
            self.pending.append({'type': 'cancel'})
        while self.pending:
            event = self.pending.popleft()
            if not isinstance(event, dict):
                continue
            kind = event.get('type')
            previous = self.position
            x, y = event.get('x', self.position[0]), event.get('y', self.position[1])
            self.position = max(0, min(size[0] - 1, x)), max(0, min(size[1] - 1, y))
            if kind in ('down', 'up') and self.position != previous:
                self.pending.appendleft(event)
                kind = 'move'
            position = (self.position[1] << 16) | (self.position[0] & 0xFFFF)
            if kind == 'key':
                if interface.capture and event.get('key'):
                    capture = interface.capture
                    if event['key'] != 27:
                        interface.save(capture['field'], event['key'])
                    interface.dpg.configure_item(interface.controls[capture['field']],
                        label=capture['label'] + ': ' + external_key_name(interface.value(capture['field'])))
                    interface.capture = None
                break
            if kind == 'cancel':
                for button, mask in ((0, 1), (1, 0x10), (2, 2)):
                    if self.buttons & mask:
                        native.user.SendMessageW(renderer, {0: 0x202, 1: 0x208, 2: 0x205}[button], 0, position)
                self.buttons = 0
                break
            if kind in ('down', 'up'):
                button = event.get('button', 0)
                mask = {0: 1, 1: 0x10, 2: 2}[button]
                self.buttons = self.buttons | mask if kind == 'down' else self.buttons & ~mask
                message = {0: 0x201, 1: 0x207, 2: 0x204}[button] + (kind == 'up')
                native.user.SendMessageW(renderer, 0x200, self.buttons, position)
                native.user.SendMessageW(renderer, message, self.buttons, position)
            elif kind == 'wheel':
                native.user.SendMessageW(renderer, 0x20A, (max(-1200, min(1200, event.get('delta', 0))) & 0xFFFF) << 16, position)
            elif kind == 'move':
                native.user.SendMessageW(renderer, 0x200, self.buttons, position)
            self.remote_at = time.monotonic()
            if kind in ('move', 'down', 'up', 'wheel'):
                break

    def publish(self, image, now=None):
        now = time.monotonic() if now is None else now
        if now - self.published < 0.1 or not self.wanted():
            return
        self.published = now
        digest = hashlib.blake2b(struct.pack('<II', *image.size) + image.mode.encode('ascii'), digest_size=16)
        digest.update(image.tobytes())
        key = digest.hexdigest()
        changed = key != self.digest
        if changed:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.directory / 'frame.png.tmp'
            image.save(temporary, format='PNG', compress_level=1)
            replace_shared_file(temporary, self.directory / 'frame.png')
            self.digest = key
        if changed or now - self.metadata_at >= 0.5:
            atomic_json(self.directory / 'frame.json', {'session': self.session, 'created': time.time(),
                'revision': key, 'width': image.width, 'height': image.height}, indent=None)
            self.metadata_at = now

def external_standalone_claim(directory, session, pid):
    try:
        claim = config_json(read_limited(Path(directory) / 'external' / 'standalone.json', 4096))
        return isinstance(claim, dict) and claim.get('session') == session and claim.get('pid') == pid
    except (OSError, ValueError, TypeError):
        return False

def external_runtime(directory):
    if sys.platform != 'win32':
        return {}
    directory = Path(directory) / 'external'
    try:
        data = config_json(read_limited(directory / 'runtime.json', 4096))
        if not isinstance(data, dict) or type(data.get('pid')) is not int or not 0 < data['pid'] <= 4294967295:
            return {}
        if not isinstance(data.get('session'), str) or not re.fullmatch('[a-f0-9]{32}', data['session']):
            return {}
        build_id = data.get('build_id', '')
        if not isinstance(build_id, str) or build_id and not re.fullmatch('[a-f0-9]{64}', build_id):
            return {}
        data['build_id'] = build_id
        if data.get('closing'):
            return {}
        if type(data.get('standalone')) is not bool or type(data.get('created')) not in (int, float) or not 0 <= time.time() - data['created'] < 5:
            return {}
        if not parent_alive(data['pid']):
            return {}
        if not data['standalone']:
            data['standalone'] = external_standalone_claim(directory.parent, data['session'], data['pid'])
        return data
    except (OSError, ValueError, TypeError):
        return {}

class ExternalRuntime:

    def __init__(self, directory, parent_pid=0, session='', standalone=False, show_event=None):
        self.directory = Path(directory) / 'external'
        self.instance = None
        self.primary = False
        self.parent_pid = parent_pid
        self.session = session if re.fullmatch('[a-f0-9]{32}', session) else uuid.uuid4().hex
        self.standalone = bool(standalone)
        self.closing = False
        self.show = show_event if show_event is not None else threading.Event()
        self.checked = self.published = -math.inf
        try:
            deadline = time.monotonic() + 4
            while True:
                with external_preferences_lock(self.directory / 'launch.lock'):
                    self.instance = SingleInstance(self.directory / 'instance')
                    self.primary = self.instance.primary
                    if self.primary:
                        if standalone:
                            store = ExternalSettings(self.directory.parent)
                            if store.read()['acknowledged']:
                                store.update(enabled=True)
                        self.publish()
                        break
                    current = external_runtime(self.directory.parent)
                    if standalone and current:
                        atomic_json(self.directory / 'standalone.json', {
                            'session': current['session'], 'pid': current['pid']}, indent=None)
                        return
                    if not standalone or time.monotonic() >= deadline:
                        return
                    self.instance.close()
                    self.instance = None
                time.sleep(0.02)
            self.instance.listen(self.show.set)
        except Exception:
            self.close()
            raise

    def publish(self, now=None):
        self.published = time.monotonic() if now is None else now
        atomic_json(self.directory / 'runtime.json', {'pid': os.getpid(), 'session': self.session,
            'build_id': APP_BUILD_ID,
            'standalone': self.standalone, 'closing': self.closing, 'created': time.time()}, indent=None)

    def update(self, now, force=False):
        changed = False
        if not self.standalone and (force or now - self.checked >= 0.2):
            self.checked = now
            if external_standalone_claim(self.directory.parent, self.session, os.getpid()):
                self.standalone = True
                self.show.set()
                changed = True
        if changed or now - self.published >= 1:
            self.publish(now)
        return changed

    def close(self):
        try:
            if self.primary:
                for name in ('runtime.json', 'standalone.json'):
                    try:
                        path = self.directory / name
                        data = config_json(read_limited(path, 4096))
                        if isinstance(data, dict) and data.get('session') == self.session:
                            path.unlink(missing_ok=True)
                    except (OSError, ValueError, TypeError):
                        pass
        finally:
            if self.instance is not None:
                self.instance.close()
                self.instance = None

class ExternalManager:

    def __init__(self, directory, script, logger=None):
        self.directory = Path(directory)
        self.script = Path(script)
        self.log = logger or (lambda message: None)
        self.settings = ExternalSettings(directory)
        self.stop_path = self.settings.path.parent / 'session.stop'
        self.process = None
        self.session = ''
        self.active = False
        self.retry_at = 0.0
        self.lock = threading.RLock()
        self.channel = None
        self.runtime = {}
        self.lua_pending = 0
        self.stale_pid = 0
        self._view_schema = [group for group in external_ui_schema() if group['tab'] != 'settings']
        self._view_schema_key = hashlib.blake2b(json.dumps(self._view_schema, sort_keys=True,
            allow_nan=False).encode(), digest_size=16).hexdigest()
        self._view_token = None
        self._view_revision = ''

    @staticmethod
    def supported():
        return sys.platform == 'win32'

    def initialize(self, enabled):
        with self.lock, external_preferences_lock(self.settings.path.parent / 'launch.lock'):
            if self.supported() and self._running():
                return self.settings.read()['enabled']
            enabled = bool(enabled and self.supported() and self.settings.read()['acknowledged'])
            self.settings.update(enabled=enabled)
            return enabled

    def configure(self, enabled, launch=True):
        enabled = bool(enabled)
        if enabled and not self.supported():
            raise RuntimeError('Windows required')
        with self.lock:
            if enabled and not self.settings.read()['acknowledged']:
                raise RuntimeError('External confirmation required')
            self.settings.update(enabled=enabled)
            if launch and self.active and not enabled:
                self._stop_child()
            started = launch and self.active and enabled and self._start_child()
        if started:
            self.log('[+] External companion started')

    def start_if_enabled(self):
        with self.lock:
            self.active = True
            started = self._start_child()
        if started:
            self.log('[+] External companion started')

    def _command(self):
        arguments = ['--external-companion', str(self.directory), str(os.getpid()), str(self.stop_path)]
        if getattr(sys, 'frozen', False):
            return [str(Path(sys.executable).resolve()), *arguments]
        return [str(Path(sys.executable).resolve()), str(self.script.resolve()), *arguments]

    def _clear_child(self):
        self.process = None
        self.session = ''
        self.channel = None
        self.runtime = {}

    def _running(self):
        if self.stale_pid:
            if parent_alive(self.stale_pid):
                self.stop_path.parent.mkdir(parents=True, exist_ok=True)
                self.stop_path.touch()
                return True
            self.stale_pid = 0
            self.stop_path.unlink(missing_ok=True)
        runtime = external_runtime(self.directory)
        if runtime:
            if not runtime['standalone'] and runtime['build_id'] != APP_BUILD_ID:
                self.stale_pid = runtime['pid']
                self.runtime = runtime
                if self.session != runtime['session'] or self.channel is None:
                    self.session = runtime['session']
                    self.channel = ExternalUiChannel(self.directory, self.session)
                self.stop_path.parent.mkdir(parents=True, exist_ok=True)
                self.stop_path.touch()
                return True
            self.runtime = runtime
            if self.session != runtime['session'] or self.channel is None:
                self.session = runtime['session']
                self.channel = ExternalUiChannel(self.directory, self.session)
            return True
        if self.process is not None:
            if self.process.poll() is None:
                return True
            self.retry_at = time.monotonic() + 10
        self._clear_child()
        return False

    def _start_child(self):
        configured = self.settings.read()
        if not configured['enabled'] or not configured['acknowledged']:
            return False
        if not self.supported():
            raise RuntimeError('Windows required')
        if self._running():
            return False
        self.stop_path.unlink(missing_ok=True)
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        session = uuid.uuid4().hex
        channel = ExternalUiChannel(self.directory, session)
        environment = {**os.environ, 'SYNTAX_EXTERNAL_SESSION': session, 'SYNTAX_FULL_UI': '1'}
        environment.pop('PYINSTALLER_RESET_ENVIRONMENT', None)
        process = subprocess.Popen(self._command(), cwd=str(self.script.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags, env=environment)
        self.process = process
        self.session = session
        self.channel = channel
        self.retry_at = 0.0
        return True

    def start(self):
        with self.lock:
            started = self._start_child()
        if started:
            self.log('[+] External companion started')

    def _stop_child(self, preserve_standalone=False):
        with self.lock:
            process = self.process
            with external_preferences_lock(self.settings.path.parent / 'launch.lock'):
                runtime = external_runtime(self.directory)
                if preserve_standalone and runtime.get('standalone'):
                    self._clear_child()
                    return
            try:
                if process is None:
                    if self.stale_pid and parent_alive(self.stale_pid):
                        self.stop_path.parent.mkdir(parents=True, exist_ok=True)
                        self.stop_path.touch()
                    return
                self.stop_path.parent.mkdir(parents=True, exist_ok=True)
                self.stop_path.touch()
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                if preserve_standalone and external_runtime(self.directory).get('standalone'):
                    return
                if process.poll() is None:
                    try:
                        process.terminate()
                        process.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        try:
                            process.kill()
                        finally:
                            process.wait(timeout=2)
            finally:
                self._clear_child()
                self.stop_path.unlink(missing_ok=True)

    def status(self):
        messages = []
        with self.lock:
            configured = self.settings.read()
            running = self._running()
            if self.active and configured['enabled'] and not running and self.supported() and time.monotonic() >= self.retry_at:
                try:
                    if self._start_child():
                        messages.append('[+] External companion started')
                except (OSError, RuntimeError) as error:
                    self.retry_at = time.monotonic() + 10
                    messages.extend(('[!] External companion failed', '[!] ' + str(error)))
                running = self._running()
            detail = {}
            if running:
                try:
                    status = config_json(read_limited(self.settings.path.parent / 'status.json', 16384))
                    bound = isinstance(status, dict) and (status.get('session') == self.session if self.session else self.process is not None and status.get('pid') == self.process.pid)
                    if bound and type(status.get('pid')) is int and 0 < status['pid'] <= 4294967295 and type(status.get('created')) in (int, float) and 0 <= time.time() - status['created'] < 5:
                        detail = {key: status[key] for key in ('state', 'message', 'players', 'version', 'place_id') if key in status}
                except (OSError, ValueError, TypeError):
                    pass
            result = {'enabled': configured['enabled'], 'acknowledged': configured['acknowledged'], 'running': running,
                'supported': self.supported(), 'path': str(self.settings.path), 'players': 0, **detail}
        for message in messages:
            self.log(message)
        return result

    def shutdown(self):
        with self.lock:
            self.active = False
            self._stop_child(preserve_standalone=True)

    def frame(self, revision='', events=None, active=True, viewport=None):
        with self.lock:
            if not self._running() or not self.channel:
                return {'ok': True, 'revision': '', 'frame': None}
            return self.channel.request(revision, events, active, viewport)

    def view(self, revision='', active=True):
        if not isinstance(revision, str) or len(revision) > 64 or type(active) is not bool:
            raise ValueError('Invalid external view')
        with self.lock:
            config = self.settings.read()
            if self._running() and self.channel:
                self.channel.controls_view(active)
                snapshot_key, snapshot_body, decoded = self.channel._read_state()
                source = str(self.channel.directory), self.channel.session
            else:
                snapshot = {'state': 'waiting', 'message': 'Waiting for Roblox', 'players': [], 'selected': 0,
                    'writes': False, 'explorer': empty_external_explorer(), 'menu_open': False}
                snapshot_body = json.dumps(snapshot).encode()
                decoded = snapshot
                snapshot_key, source = 'waiting', None
            settings_key = hashlib.blake2b(json.dumps(config, sort_keys=True,
                allow_nan=False).encode(), digest_size=16).hexdigest()
            token = source, snapshot_key, settings_key, self._view_schema_key
            if token != self._view_token:
                self._view_revision = hashlib.blake2b(json.dumps(token).encode(), digest_size=16).hexdigest()
                self._view_token = token
            data = None
            if self._view_revision != revision:
                try:
                    snapshot = decoded if decoded is not None else json.loads(snapshot_body)
                except (ValueError, TypeError, RecursionError):
                    snapshot = json.loads(self.channel.waiting_body)
                    self._view_token = source, 'waiting', settings_key, self._view_schema_key
                    self._view_revision = hashlib.blake2b(json.dumps(self._view_token).encode(), digest_size=16).hexdigest()
                if self._view_revision != revision:
                    data = {'settings': config, 'snapshot': snapshot, 'schema': copy.deepcopy(self._view_schema)}
            return {'ok': True, 'revision': self._view_revision, 'data': data}

    def set_setting(self, field, value):
        if not isinstance(field, str):
            raise ValueError('Invalid external setting')
        controls = {item['field']: item for group in external_ui_schema() for item in group['controls']}
        group, separator, name = field.partition('.')
        if field == 'ignored':
            if not isinstance(value, list) or len(value) > 128 or not all(type(item) is int and 0 < item < 1 << 63 for item in value):
                raise ValueError('Invalid ignored players')
        elif field not in controls:
            raise ValueError('Unknown external setting')
        else:
            kind = controls[field]['kind']
            valid = type(value) is bool if kind == 'bool' else isinstance(value, str) and value in EXTERNAL_CHOICES[field] if kind == 'choice' else isinstance(value, list) and len(value) == 4 and all(type(item) in (int, float) and math.isfinite(item) and 0 <= item <= 255 for item in value) if kind == 'color' else type(value) in (int, float) and math.isfinite(value) and (kind != 'key' or type(value) is int)
            if not valid:
                raise ValueError('Invalid external value')
        with self.lock:
            config = self.settings.read()
            if not config['enabled'] or not config['acknowledged']:
                raise ValueError('Enable External first')
            config = self.settings.update(**{group: {name: value} if separator else value})
            return {'ok': True, 'settings': config}

    def command(self, action, values=None):
        values = validate_external_action(action, values)
        with self.lock:
            config = self.settings.read()
            if not config['enabled'] or not self._running() or not self.channel:
                raise ValueError('External is not running')
            self.channel.send_command(action, values)
        return {'ok': True, 'queued': True}

    def lua_call(self, values):
        values = validate_lua_call(values)
        with self.lock:
            config = self.settings.read()
            if not config['enabled'] or not config['acknowledged'] or not self._running() or not self.channel:
                raise ValueError('External is not running')
            if self.lua_pending >= 32:
                raise ValueError('Lua bridge is busy')
            channel = self.channel
            request = uuid.uuid4().hex
            path = channel.directory / 'lua' / (request + '.json')
            self.lua_pending += 1
        try:
            channel.send_command('lua_call', {**values, 'request': request, 'expires': time.time() + 3})
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                try:
                    reply = config_json(read_limited(path, 1024 * 1024))
                    if not isinstance(reply, dict) or reply.get('session') != channel.session or reply.get('request') != request:
                        raise ValueError('Invalid Lua reply')
                    if not isinstance(reply.get('result'), dict):
                        raise ValueError('Invalid Lua reply')
                    return reply['result']
                except FileNotFoundError:
                    time.sleep(0.01)
            raise ValueError('Lua bridge timed out')
        finally:
            try:
                path.unlink(missing_ok=True)
            finally:
                with self.lock:
                    self.lua_pending -= 1

def validate_lua_call(values, internal=False):
    fields = {'job', 'op', 'ref', 'key', 'args'}
    if internal:
        fields.update(('request', 'expires'))
    if not isinstance(values, dict) or set(values) - fields:
        raise ValueError('Invalid Lua call')
    if not isinstance(values.get('job'), str) or not re.fullmatch('[a-f0-9]{32}', values['job']):
        raise ValueError('Invalid Lua job')
    if values.get('op') not in ('root', 'get', 'set', 'children', 'find', 'service', 'parent', 'release'):
        raise ValueError('Invalid Lua operation')
    if type(values.get('ref', 0)) is not int or not 0 <= values.get('ref', 0) <= 4096:
        raise ValueError('Invalid Lua reference')
    if not isinstance(values.get('key', ''), str) or len(values.get('key', '')) > 160:
        raise ValueError('Invalid Lua key')
    args = values.get('args', [])
    if not isinstance(args, list) or len(args) > 3:
        raise ValueError('Invalid Lua arguments')
    for value in args:
        if value is not None and not (type(value) is bool or isinstance(value, str) and len(value) <= 160 or type(value) in (int, float) and -1e15 <= value <= 1e15 and math.isfinite(value)):
            raise ValueError('Invalid Lua value')
    if internal:
        if not isinstance(values.get('request'), str) or not re.fullmatch('[a-f0-9]{32}', values['request']):
            raise ValueError('Invalid Lua request')
        if type(values.get('expires')) not in (int, float) or not 0 <= values['expires'] <= 1e12 or not math.isfinite(values['expires']):
            raise ValueError('Invalid Lua deadline')
    return {**values, 'ref': values.get('ref', 0), 'key': values.get('key', ''), 'args': args}

def validate_external_action(action, values):
    if action == 'lua_call':
        return validate_lua_call(values, internal=True)
    allowed = {'refresh': (), 'select': ('id',), 'explore': ('address', 'expanded', 'more'),
        'inspect': ('address',), 'property': ('address', 'field', 'value'), 'teleport': (),
        'spectate': (), 'restore': (), 'menu': ('visible',)}
    if not isinstance(action, str) or action not in allowed or values is not None and not isinstance(values, dict):
        raise ValueError('Invalid external action')
    values = values or {}
    if set(values) - set(allowed[action]):
        raise ValueError('Invalid external arguments')
    for name, value in values.items():
        if name in ('address', 'id') and (type(value) is not int or not -(1 << 47) < value < 1 << 47):
            raise ValueError('Invalid external address')
        if name in ('expanded', 'more', 'visible') and type(value) is not bool:
            raise ValueError('Invalid external switch')
    if action in ('select', 'explore', 'inspect', 'property') and ('id' if action == 'select' else 'address') not in values:
        raise ValueError('External address required')
    if action == 'menu' and 'visible' not in values:
        raise ValueError('Menu visibility required')
    if action == 'property':
        if values.get('field') not in EXTERNAL_WRITE_RULES:
            raise ValueError('Invalid external property')
        value = values.get('value')
        items = value if isinstance(value, list) else [value]
        if not 1 <= len(items) <= 3 or not all(type(item) in (int, float) and math.isfinite(item) for item in items):
            raise ValueError('Invalid external property value')
    return values

def windows_api():
    global _USER, _KERNEL
    if _USER is not None:
        return _USER, _KERNEL
    user = ctypes.WinDLL('user32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    user.GetForegroundWindow.argtypes = []
    user.GetForegroundWindow.restype = wintypes.HWND
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    user.SetForegroundWindow.restype = wintypes.BOOL
    user.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user.GetAsyncKeyState.restype = ctypes.c_short
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.ShowWindow.restype = wintypes.BOOL
    user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user.GetWindowLongW.restype = wintypes.LONG
    user.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    user.SetWindowLongW.restype = wintypes.LONG
    user.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
    user.SetLayeredWindowAttributes.restype = wintypes.BOOL
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _USER, _KERNEL = user, kernel
    return _USER, _KERNEL

def parent_alive(pid):
    if pid <= 0:
        return True
    _, kernel = windows_api()
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    code = wintypes.DWORD()
    try:
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value == 259)
    finally:
        kernel.CloseHandle(handle)

def foreground_process(window=None):
    user, kernel = windows_api()
    window = user.GetForegroundWindow() if window is None else window
    if not window:
        return None, ''
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(window, ctypes.byref(pid))
    handle = kernel.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return window, ''
    path = ctypes.create_unicode_buffer(32768)
    size = wintypes.DWORD(len(path))
    try:
        if kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return window, Path(path.value).name.casefold()
        return window, ''
    finally:
        kernel.CloseHandle(handle)

def viewport_handle():
    user, _ = windows_api()
    window = user.FindWindowW(None, VIEWPORT_TITLE)
    pid = wintypes.DWORD()
    if window:
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value == os.getpid():
            return window
    native = external_windows_api()
    found = []

    def scan(handle, parameter):
        current = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(current))
        if current.value == os.getpid():
            title = ctypes.create_unicode_buffer(128)
            if user.GetWindowTextW(handle, title, len(title)) and title.value == VIEWPORT_TITLE:
                found.append(handle)
                return False
        return True
    native.user.EnumWindows(native.enum_callback(scan), 0)
    return found[0] if found else 0

def show_window(handle, visible):
    user, _ = windows_api()
    user.ShowWindow(wintypes.HWND(handle), 4 if visible else 0)

def set_opacity(handle, value, color_key=None):
    user, _ = windows_api()
    window = wintypes.HWND(handle)
    style = user.GetWindowLongW(window, -20)
    user.SetWindowLongW(window, -20, style | 0x80000)
    if not user.SetLayeredWindowAttributes(window, 0 if color_key is None else color_key,
        round(max(0.5, min(1.0, value)) * 255), 2 if color_key is None else 3):
        raise OSError('Window transparency setup failed')

def rgba(color):
    return (*color, 255)

EXTERNAL_REQUIRED = {
    'Instance': ('Name', 'ClassDescriptor', 'ClassName', 'Parent', 'ChildrenStart', 'ChildrenEnd'),
    'FakeDataModel': ('Pointer', 'RealDataModel'), 'VisualEngine': ('Pointer', 'ViewMatrix'),
    'DataModel': ('Workspace',), 'Player': ('LocalPlayer', 'ModelInstance'),
    'Humanoid': ('Health', 'MaxHealth'), 'BasePart': ('Primitive',),
    'Primitive': ('Position', 'Rotation', 'Size'), 'Camera': ('Position', 'Rotation'),
    'Workspace': ('CurrentCamera',),
}
EXTERNAL_PART_CLASSES = ('Part', 'MeshPart', 'UnionOperation', 'WedgePart', 'TrussPart', 'CornerWedgePart', 'Seat', 'VehicleSeat', 'SpawnLocation')
EXTERNAL_BODY_PARTS = ('Head', 'HumanoidRootPart', 'Torso', 'UpperTorso', 'LowerTorso',
    'Left Arm', 'Right Arm', 'Left Leg', 'Right Leg', 'LeftUpperArm', 'LeftLowerArm',
    'LeftHand', 'RightUpperArm', 'RightLowerArm', 'RightHand', 'LeftUpperLeg',
    'LeftLowerLeg', 'LeftFoot', 'RightUpperLeg', 'RightLowerLeg', 'RightFoot')
EXTERNAL_SKELETON = (('Head', 'UpperTorso'), ('UpperTorso', 'LowerTorso'),
    ('UpperTorso', 'LeftUpperArm'), ('LeftUpperArm', 'LeftLowerArm'), ('LeftLowerArm', 'LeftHand'),
    ('UpperTorso', 'RightUpperArm'), ('RightUpperArm', 'RightLowerArm'), ('RightLowerArm', 'RightHand'),
    ('LowerTorso', 'LeftUpperLeg'), ('LeftUpperLeg', 'LeftLowerLeg'), ('LeftLowerLeg', 'LeftFoot'),
    ('LowerTorso', 'RightUpperLeg'), ('RightUpperLeg', 'RightLowerLeg'), ('RightLowerLeg', 'RightFoot'),
    ('Head', 'Torso'), ('Torso', 'Left Arm'), ('Torso', 'Right Arm'),
    ('Torso', 'Left Leg'), ('Torso', 'Right Leg'))
EXTERNAL_BOX_EDGES = ((0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3),
    (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7))

def validate_external_profile(document):
    if not isinstance(document, dict) or document.get('schema') != 1:
        raise ValueError('Invalid external profile')
    version = document.get('version')
    if not isinstance(version, str) or not re.fullmatch('version-[a-fA-F0-9]{8,64}', version):
        raise ValueError('External version required')
    if document.get('source') not in ('theo', 'local') or not isinstance(document.get('offsets'), dict):
        raise ValueError('Invalid external offsets')
    offsets = {}
    for group, fields in EXTERNAL_PROFILE_FIELDS.items():
        raw = document['offsets'].get(group, {})
        if not isinstance(raw, dict):
            raise ValueError('Invalid offset group')
        offsets[group] = {}
        for field in fields:
            if field not in raw:
                continue
            value = raw[field]
            maximum = 0x7FFFFFFF if field == 'Pointer' else 0x4000
            if type(value) is not int or not 0 <= value < maximum:
                raise ValueError('Invalid external offset')
            if field == 'Pointer' and (value < 4096 or value % 8):
                raise ValueError('Invalid module pointer')
            offsets[group][field] = value
        if any(field not in offsets[group] for field in EXTERNAL_REQUIRED.get(group, ())):
            raise ValueError('Incomplete external profile')
    if offsets['Instance']['ChildrenEnd'] not in (8, 16):
        raise ValueError('Invalid children layout')
    if offsets['Instance']['Name'] == 0 and not offsets['Instance'].get('NameContainer'):
        raise ValueError('Name container required')
    return {'schema': 1, 'version': version.lower(), 'source': document['source'], 'offsets': offsets}

def parse_external_profile(content):
    if isinstance(content, bytes):
        content = content.decode('utf-8-sig')
    if not isinstance(content, str) or len(content.encode('utf-8')) > DOWNLOAD_MAX_BYTES:
        raise ValueError('External profile too large')
    if content.lstrip().startswith('{'):
        return validate_external_profile(config_json(content))
    versions = set(item.lower() for item in re.findall(
        r'(?<![\w-])version-[a-fA-F0-9]{8,64}(?![\w-])', content))
    if len(versions) != 1:
        raise ValueError('External version ambiguous')
    content = re.sub(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')|//[^\r\n]*|/\*.*?\*/',
        lambda match: match[1] or ' ', content, flags=re.S)
    offsets = {}
    pattern = r'(?:uintptr_t|uint64_t)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(0x[0-9a-fA-F]+|[0-9]+)\s*;'
    for group in EXTERNAL_PROFILE_FIELDS:
        sections = re.findall(r'namespace\s+' + group + r'\s*\{([^{}]*)\}', content, re.S)
        values = {}
        for section in sections:
            for field, raw in re.findall(pattern, section):
                if field not in EXTERNAL_PROFILE_FIELDS[group]:
                    continue
                value = int(raw, 16 if raw.lower().startswith('0x') else 10)
                if field in values and values[field] != value:
                    raise ValueError('Conflicting external offsets')
                values[field] = value
        offsets[group] = values
    external_markers = ('Health', 'Position', 'Rotation', 'FieldOfView', 'Primitive', 'ModelInstance')
    if ("Leito's Offsets" in content and re.search(r'namespace\s+Offsets\s*\{', content)
            and not any(re.search(r'\b' + marker + r'\b\s*=', content) for marker in external_markers)):
        raise ValueError("Leito Offsets.hpp does not include Syntax external fields (camera, humanoid, and primitive offsets)")
    return validate_external_profile({'schema': 1, 'version': versions.pop(), 'source': 'theo', 'offsets': offsets})

class ExternalProfileStore:

    def __init__(self, directory, get=None):
        self._temporary = tempfile.TemporaryDirectory(prefix='syntax-external-offsets-')
        self.directory = Path(self._temporary.name) / 'offsets'
        self.get = get
        self.cancel = threading.Event()
        self.checked = -math.inf
        self.attempted = {}
        self.failures = {}
        self.cached = {}
        self.pending = {}
        self.lock = threading.RLock()

    def close(self):
        self.cancel.set()
        with self.lock:
            self.cached.clear()
            self.attempted.clear()
            self.failures.clear()
            self._temporary.cleanup()

    def save(self, document):
        document = validate_external_profile(document)
        path = self.directory / (document['version'] + '.json')
        with self.lock:
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            atomic_json(path, document)
            self.cached[document['version']] = copy.deepcopy(document)
        return path

    def _download(self, version, pending):
        try:
            document = download_current_offsets(EXTERNAL_OFFSET_URL, version,
                parse_external_profile, self.get, self.cancel)
            with self.lock:
                if self.cancel.is_set():
                    raise RuntimeError('Download cancelled')
                self.save(document)
                self.failures.pop(version, None)
        except Exception as error:
            with self.lock:
                if not self.cancel.is_set():
                    self.failures[version] = error
            pending.set_exception(error)
        else:
            pending.set_result(document)
        finally:
            with self.lock:
                if self.pending.get(version) is pending:
                    self.pending.pop(version)

    def document(self, version, force=False, background=False):
        if not isinstance(version, str) or not re.fullmatch('version-[a-fA-F0-9]{8,64}', version):
            raise ValueError('Roblox version unavailable')
        version = version.lower()
        with self.lock:
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            document = self.cached.get(version)
            if document is not None and document['source'] != 'theo':
                document = None
            path = self.directory / (version + '.json')
            if document is None and path.is_file():
                try:
                    candidate = validate_external_profile(config_json(read_limited(path, 65536)))
                    if candidate['version'] == version and candidate['source'] == 'theo':
                        document = candidate
                except (OSError, ValueError):
                    pass
            if document is not None:
                self.cached[version] = document
            now = time.monotonic()
            pending = self.pending.get(version)
            launch = pending is None and (force or now - self.attempted.get(version, -math.inf) >= 30)
            if launch:
                self.checked = now
                self.attempted[version] = now
                pending = self.pending[version] = Future()
            if background and not force and document is not None:
                if launch:
                    try:
                        threading.Thread(target=self._download, args=(version, pending),
                            name='syntax-external-offsets', daemon=True).start()
                    except RuntimeError as error:
                        self.pending.pop(version)
                        pending.set_exception(error)
                        raise
                return copy.deepcopy(document)
        if launch:
            self._download(version, pending)
        if pending is not None:
            try:
                document = pending.result()
            except (OSError, ValueError, RuntimeError, requests.RequestException):
                if force or document is None or self.cancel.is_set():
                    raise
        with self.lock:
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            if document is None or document['version'] != version:
                if version in self.failures:
                    raise self.failures[version]
                raise ValueError('Offsets unavailable for Roblox ' + version)
            return copy.deepcopy(document)

EXTERNAL_WRITE_RULES = {
    'Humanoid.Walkspeed': ('f', ('Humanoid',), 1, 250),
    'Humanoid.JumpPower': ('f', ('Humanoid',), 1, 300),
    'Humanoid.JumpHeight': ('f', ('Humanoid',), 1, 100),
    'Humanoid.HipHeight': ('f', ('Humanoid',), 0, 30),
    'Camera.FieldOfView': ('f', ('Camera',), math.radians(20), math.radians(120)),
    'Camera.Rotation': ('9f', ('Camera',), -1.01, 1.01),
    'Camera.CameraSubject': ('Q', ('Camera',), 65536, (1 << 47) - 1),
    'Primitive.Position': ('3f', EXTERNAL_PART_CLASSES, -10000000, 10000000),
    'Primitive.AssemblyLinearVelocity': ('3f', EXTERNAL_PART_CLASSES, -1000, 1000),
    'Primitive.Size': ('3f', EXTERNAL_PART_CLASSES, 0.1, 20),
    'Primitive.Flags': ('B', EXTERNAL_PART_CLASSES, 0, 255),
    'World.Gravity': ('f', ('Workspace',), 0, 1000),
    'Lighting.Brightness': ('f', ('Lighting',), 0, 10),
    'Lighting.ClockTime': ('q', ('Lighting',), 0, 86400000000),
    'Lighting.FogStart': ('f', ('Lighting',), 0, 100000),
    'Lighting.FogEnd': ('f', ('Lighting',), 0, 100000),
    'Lighting.GlobalShadows': ('B', ('Lighting',), 0, 1),
    'Lighting.Ambient': ('3f', ('Lighting',), 0, 1),
    'Lighting.OutdoorAmbient': ('3f', ('Lighting',), 0, 1),
}

class ExternalMemory:

    def __init__(self, process, profile, write_backend=None):
        self.process = process
        self.profile = validate_external_profile(profile)
        if self.profile['version'] != process.identity.get('version', '').lower():
            raise ValueError('External offsets version mismatch')
        self.offsets = self.profile['offsets']
        self.write_backend = write_backend
        self.write_handle = None
        self.write_enabled = False
        self.background_writes = False
        self.names = {}
        self.classes = {}
        self.read_count = 0
        self.journal = ExternalWriteJournal(self)

    @staticmethod
    def pointer(value):
        return type(value) is int and 65536 <= value < 1 << 47 and value % 8 == 0

    def offset(self, group, field):
        return self.offsets.get(group, {}).get(field)

    def read(self, address, size):
        if type(address) is not int or not 65536 <= address < 1 << 47 or not 0 < size <= 65536 or address + size >= 1 << 47:
            return None
        self.read_count += 1
        return self.process.read(address, size)

    def scalar(self, address, fmt='Q', default=0):
        size = struct.calcsize('<' + fmt)
        data = self.read(address, size)
        return struct.unpack('<' + fmt, data)[0] if data is not None and len(data) == size else default

    def field(self, address, group, name, fmt='Q', default=0):
        offset = self.offset(group, name)
        return self.scalar(address + offset, fmt, default) if self.pointer(address) and offset is not None else default

    def read_pointer(self, address, label):
        value = self.scalar(address, default=None)
        if value is None:
            raise ValueError(label + ' pointer unreadable')
        if value != 0 and not self.pointer(value):
            raise ValueError('Invalid ' + label + ' pointer')
        return value

    def pointer_field(self, address, group, name):
        offset = self.offset(group, name)
        if address == 0 or offset is None:
            return 0
        if not self.pointer(address):
            raise ValueError('Invalid ' + group + ' pointer')
        return self.read_pointer(address + offset, group)

    def text(self, address, limit=160):
        raw = self.read(address, 32)
        if raw is None or len(raw) != 32:
            return ''
        length, capacity = struct.unpack_from('<QQ', raw, 16)
        if length > limit or capacity < length or capacity > 4096 or capacity < 15:
            return ''
        if not length:
            return ''
        if capacity < 16:
            data = raw[:length]
        else:
            pointer = struct.unpack_from('<Q', raw)[0]
            data = self.read(pointer, length) if self.pointer(pointer) else None
        if not data or b'\x00' in data:
            return ''
        value = data.decode('utf-8', errors='replace')
        return ''.join(character for character in value if ord(character) >= 32)[:limit]

    def name(self, address, refresh=False):
        cached = self.names.get(address)
        if cached and not refresh and time.monotonic() - cached[0] < 1:
            return cached[1]
        if not self.pointer(address):
            return ''
        container = self.offset('Instance', 'NameContainer')
        pointer = self.field(address, 'Instance', 'NameContainer') if container is not None else self.field(address, 'Instance', 'Name')
        value = self.text(pointer + (self.offset('Instance', 'Name') or 0)) if self.pointer(pointer) and container is not None else self.text(pointer) if self.pointer(pointer) else ''
        if len(self.names) >= 8192:
            self.names.clear()
        self.names[address] = (time.monotonic(), value)
        return value

    def class_name(self, address, refresh=False, strict=False):
        cached = self.classes.get(address)
        if cached and not refresh and time.monotonic() - cached[0] < 1:
            return cached[1]
        field = self.pointer_field if strict else self.field
        descriptor = field(address, 'Instance', 'ClassDescriptor')
        pointer = field(descriptor, 'Instance', 'ClassName')
        value = self.text(pointer, 80) if self.pointer(pointer) else ''
        if strict and pointer and not value:
            raise ValueError('Instance class unreadable')
        if len(self.classes) >= 8192:
            self.classes.clear()
        self.classes[address] = (time.monotonic(), value)
        return value

    def instance(self, address):
        if not self.pointer(address):
            return None
        kind = self.class_name(address)
        name = self.name(address)
        if not kind or not name:
            return None
        return {'address': address, 'name': name, 'class': kind, 'parent': self.field(address, 'Instance', 'Parent')}

    def child_span(self, address):
        container = self.pointer_field(address, 'Instance', 'ChildrenStart')
        if not container:
            return (0, 0)
        start = self.scalar(container, default=None)
        end = self.scalar(container + self.offset('Instance', 'ChildrenEnd'), default=None)
        if start is None or end is None:
            raise ValueError('Children span unreadable')
        if start == end and (start == 0 or self.pointer(start)):
            return (0, 0)
        if not self.pointer(start) or type(end) is not int or not start < end < 1 << 47 or (end - start) % 16:
            raise ValueError('Invalid children layout')
        return (start, (end - start) // 16)

    def child_count(self, address):
        return self.child_span(address)[1]

    def child_page(self, address, start_index=0, limit=512):
        start, total = self.child_span(address)
        if type(start_index) is not int or type(limit) is not int or start_index < 0 or limit <= 0 or start_index >= total:
            return (total, min(total, max(0, start_index)) if type(start_index) is int else 0, ())
        count = min(limit, 2048, total - start_index)
        raw = self.read(start + start_index * 16, count * 16)
        if raw is None or len(raw) != count * 16:
            raise ValueError('Children page unreadable')
        children = []
        seen = {address}
        for index in range(count):
            pointer = struct.unpack_from('<Q', raw, index * 16)[0]
            if pointer and not self.pointer(pointer):
                raise ValueError('Invalid child pointer')
            if self.pointer(pointer) and pointer not in seen and self.pointer_field(pointer, 'Instance', 'Parent') == address:
                children.append((start_index + index, pointer))
                seen.add(pointer)
        return (total, start_index + count, tuple(children))

    def children(self, address, limit=512, start_index=0):
        return tuple(pointer for index, pointer in self.child_page(address, start_index, limit)[2])

    def all_children(self, address):
        cursor = 0
        seen = set()
        while self.process.alive():
            total, following, children = self.child_page(address, cursor, 256)
            if following <= cursor:
                return
            for index, pointer in children:
                if pointer not in seen:
                    seen.add(pointer)
                    yield pointer
            cursor = following
            if cursor >= total:
                return

    def find(self, parent, name, class_only=False, strict=False):
        return next((child for child in self.all_children(parent) if (self.class_name(child, strict, strict) if class_only else self.name(child)) == name), 0)

    def global_pointer(self, group):
        offset = self.offset(group, 'Pointer')
        if offset is None:
            return 0
        if offset + 8 > self.process.image_size:
            raise ValueError('Invalid ' + group + ' layout')
        address = self.process.base_address + offset
        if not self.process.is_data_address(address, 8):
            raise ValueError('Invalid ' + group + ' section')
        return self.read_pointer(address, group)

    def roots(self):
        failures = []

        def attempt(operation):
            try:
                return operation()
            except (OSError, ValueError) as error:
                failures.append(str(error))
                return 0

        visual = attempt(lambda: self.global_pointer('VisualEngine'))

        def candidates():
            fake = attempt(lambda: self.global_pointer('FakeDataModel'))
            yield attempt(lambda: self.pointer_field(fake, 'FakeDataModel', 'RealDataModel'))
            visual_fake = attempt(lambda: self.pointer_field(visual, 'VisualEngine', 'FakeDataModel'))
            yield attempt(lambda: self.pointer_field(visual_fake, 'FakeDataModel', 'RealDataModel'))
            scheduler = attempt(lambda: self.global_pointer('TaskScheduler'))
            if not scheduler:
                return
            if any(self.offset('TaskScheduler', name) is None for name in ('JobStart', 'JobEnd', 'JobName')):
                failures.append('Invalid scheduler layout')
                return
            start = attempt(lambda: self.pointer_field(scheduler, 'TaskScheduler', 'JobStart'))
            end = attempt(lambda: self.pointer_field(scheduler, 'TaskScheduler', 'JobEnd'))
            name_offset = self.offset('TaskScheduler', 'JobName')
            if start == end and (start == 0 or self.pointer(start)):
                return
            if not self.pointer(start) or not start <= end < 1 << 47 or (end - start) % 16 or name_offset is None:
                failures.append('Invalid scheduler layout')
                return
            limit = min(end, start + 16384 * 16)
            for cursor in range(start, limit, 256 * 16):
                if not self.process.alive():
                    return
                size = min(256 * 16, limit - cursor)
                raw = self.read(cursor, size)
                if not raw or len(raw) != size:
                    failures.append('Scheduler page unreadable')
                    return
                for index in range(size // 16):
                    job = struct.unpack_from('<Q', raw, index * 16)[0]
                    if self.pointer(job) and 'render' in self.text(job + name_offset).casefold():
                        if all(self.offset('RenderJob', name) is None for name in ('RealDataModel', 'FakeDataModel')):
                            failures.append('Invalid render job layout')
                            continue
                        yield attempt(lambda: self.pointer_field(job, 'RenderJob', 'RealDataModel'))
                        job_fake = attempt(lambda: self.pointer_field(job, 'RenderJob', 'FakeDataModel'))
                        yield attempt(lambda: self.pointer_field(job_fake, 'FakeDataModel', 'RealDataModel'))
            if limit < end:
                failures.append('Scheduler scan limit reached')

        seen = set()
        fallback = None
        failure = 'DataModel not ready'
        for datamodel in candidates():
            if datamodel in seen or not self.pointer(datamodel):
                continue
            seen.add(datamodel)
            try:
                kind = self.class_name(datamodel, True, True)
                if not kind:
                    continue
                if kind != 'DataModel':
                    raise ValueError('Invalid DataModel instance')
                failure = 'Roblox services not ready'
                workspace = self.pointer_field(datamodel, 'DataModel', 'Workspace')
                if self.class_name(workspace, True, True) != 'Workspace' or self.pointer_field(workspace, 'Instance', 'Parent') != datamodel:
                    workspace = self.find(datamodel, 'Workspace', True, True)
                players = self.find(datamodel, 'Players', True, True)
                if not workspace or not players or not visual:
                    continue
                camera = self.pointer_field(workspace, 'Workspace', 'CurrentCamera')
                if self.class_name(camera, True, True) != 'Camera':
                    camera = 0
                loaded = self.field(datamodel, 'DataModel', 'GameLoaded', 'B', None) if self.offset('DataModel', 'GameLoaded') is not None else None
                if loaded not in (0, 1):
                    loaded = None
                ready = loaded == 1 and bool(camera)
                roots = {'datamodel': datamodel, 'workspace': workspace, 'players': players, 'visual': visual,
                    'camera': camera, 'lighting': self.find(datamodel, 'Lighting', True, True),
                    'local_player': self.pointer_field(players, 'Player', 'LocalPlayer'), 'loaded': bool(camera) and loaded != 0,
                    'place_id': self.field(datamodel, 'DataModel', 'PlaceId'), 'game_id': self.field(datamodel, 'DataModel', 'GameId')}
            except (OSError, ValueError) as error:
                failures.append(str(error))
                continue
            if ready:
                return roots
            if fallback is None:
                fallback = roots
        if fallback is not None:
            return fallback
        raise ValueError(failures[0] if failures else failure)

    def part(self, address):
        primitive = self.field(address, 'BasePart', 'Primitive')
        fields = self.offsets['Primitive']
        if not self.pointer(primitive):
            return None
        sizes = {'Rotation': 36, 'Position': 12, 'Size': 12, 'AssemblyLinearVelocity': 12, 'Flags': 1}
        minimum = min(fields[name] for name in sizes if name in fields)
        maximum = max(fields[name] + length for name, length in sizes.items() if name in fields)
        raw = self.read(primitive + minimum, maximum - minimum)
        if not raw:
            return None
        rotation = struct.unpack_from('<9f', raw, fields['Rotation'] - minimum)
        position = struct.unpack_from('<3f', raw, fields['Position'] - minimum)
        size = struct.unpack_from('<3f', raw, fields['Size'] - minimum)
        if not ExternalGeometry.valid(position) or not ExternalGeometry.rotation_valid(rotation) or not ExternalGeometry.valid(size, 3, 10000) or any(component < 0.01 for component in size):
            return None
        velocity = struct.unpack_from('<3f', raw, fields['AssemblyLinearVelocity'] - minimum) if 'AssemblyLinearVelocity' in fields else (0.0, 0.0, 0.0)
        flags = raw[fields['Flags'] - minimum] if 'Flags' in fields else 0
        return {'address': address, 'primitive': primitive, 'position': position, 'rotation': rotation,
                'size': size, 'velocity': velocity if ExternalGeometry.valid(velocity, 3, 100000) else (0.0, 0.0, 0.0), 'flags': flags}

    def enable_writes(self, enabled):
        if not enabled:
            self.journal.restore()
            self.write_enabled = False
            if self.write_handle:
                _, kernel = windows_api()
                kernel.CloseHandle(self.write_handle)
                self.write_handle = None
            return False
        if self.write_enabled:
            return True
        if not self.process.alive() or self.profile['version'] != self.process.identity.get('version', '').lower():
            return False
        if self.write_backend is not None:
            self.write_enabled = True
            return True
        if sys.platform != 'win32':
            return False
        _, kernel = windows_api()
        self.write_handle = kernel.OpenProcess(0x38 | 0x1000, False, self.process.pid)
        self.write_enabled = bool(self.write_handle)
        return self.write_enabled

    def location(self, owner, field):
        rule = EXTERNAL_WRITE_RULES.get(field)
        if not rule or not self.pointer(owner) or self.class_name(owner, True) not in rule[1]:
            return None
        group, name = field.split('.')
        offset = self.offset(group, name)
        if offset is None:
            return None
        target = self.field(owner, 'BasePart', 'Primitive') if group == 'Primitive' else self.field(owner, 'Workspace', 'World') if group == 'World' else owner
        if not self.pointer(target):
            return None
        signature = (self.field(owner, 'Instance', 'ClassDescriptor'), self.field(owner, 'Instance', 'Parent'), target)
        return target + offset, rule, signature

    def prepare(self, owner, field, value):
        location = self.location(owner, field)
        if not location or not self.write_enabled or not self.process.alive() or self.profile['version'] != self.process.identity.get('version', '').lower():
            return None
        address, rule, signature = location
        fmt, classes, minimum, maximum = rule
        values = tuple(value) if isinstance(value, (list, tuple)) else (value,)
        if not all(type(item) in (int, float, bool) and math.isfinite(item) and minimum <= item <= maximum for item in values):
            return None
        if field == 'Camera.Rotation' and not ExternalGeometry.rotation_valid(values):
            return None
        if field == 'Camera.CameraSubject' and (not self.pointer(value) or self.class_name(value, True) != 'Humanoid'):
            return None
        try:
            data = struct.pack('<' + fmt, *values)
        except (struct.error, OverflowError):
            return None
        if field == 'Primitive.Flags':
            mask = self.offset('PrimitiveFlags', 'CanCollide')
            current = self.scalar(address, 'B', -1)
            if mask is None or current < 0 or (current ^ data[0]) & ~mask:
                return None
        return address, data, signature

    def write_bytes(self, address, data, restoring=False):
        if not self.write_enabled or not self.process.alive() or len(data) not in (1, 4, 8, 12, 36) or (len(data) > 1 and address % 4):
            return False
        if self.write_backend is None and not restoring and not self.background_writes and not external_process_focused(self.process.pid):
            return False
        if self.process.base_address <= address < self.process.base_address + self.process.image_size:
            return False
        region = self.process.query_region(address)
        if not region or region['state'] != 0x1000 or region['protect'] not in (4, 8) or region['type'] != 0x20000 or address < region['base'] or address + len(data) > region['base'] + region['size']:
            return False
        if self.write_backend is not None:
            return bool(self.write_backend(address, data))
        buffer = ctypes.create_string_buffer(data)
        count = ctypes.c_size_t()
        return bool(_k32.WriteProcessMemory(self.write_handle, ctypes.c_void_p(address), buffer, len(data), ctypes.byref(count)) and count.value == len(data))

    def properties(self, owner):
        item = self.instance(owner)
        if not item:
            return ()
        result = []
        for field, rule in EXTERNAL_WRITE_RULES.items():
            if field in ('Camera.Rotation', 'Camera.CameraSubject', 'Primitive.Flags') or item['class'] not in rule[1]:
                continue
            location = self.location(owner, field)
            if not location:
                continue
            raw = self.read(location[0], struct.calcsize('<' + rule[0]))
            if not raw:
                continue
            values = struct.unpack('<' + rule[0], raw)
            if not all(math.isfinite(value) for value in values):
                continue
            value = list(values) if len(values) > 1 else values[0]
            if field == 'Camera.FieldOfView':
                value = math.degrees(value)
            elif field == 'Lighting.ClockTime':
                value /= 3600000000
            result.append({'field': field, 'value': value, 'minimum': rule[2], 'maximum': rule[3]})
        for group, name, fmt in (('Humanoid', 'Health', 'f'), ('Humanoid', 'MaxHealth', 'f')):
            if item['class'] == group:
                value = self.field(owner, group, name, fmt, math.nan)
                if math.isfinite(value):
                    result.append({'field': group + '.' + name, 'value': value, 'readonly': True})
        return tuple(result)

    def close(self):
        self.enable_writes(False)
        self.process.close()

class ExternalWriteJournal:

    def __init__(self, memory):
        self.memory = memory
        self.leases = {}
        self.blocked = set()

    def apply(self, owner, field, value, persistent=True):
        key = (owner, field)
        if key in self.blocked:
            return False
        prepared = self.memory.prepare(owner, field, value)
        if not prepared:
            return False
        address, data, signature = prepared
        current = self.memory.read(address, len(data))
        if current is None:
            return False
        lease = self.leases.get(key)
        if lease and (lease['signature'] != signature or lease['address'] != address or current != lease['last']):
            self.leases.pop(key)
            self.blocked.add(key)
            return False
        if current == data:
            return True
        if not self.memory.write_bytes(address, data):
            return False
        if persistent:
            self.leases[key] = {'address': address, 'signature': signature, 'original': lease['original'] if lease else current, 'last': data}
        return True

    def restore(self, keep=()):
        keep = set(keep)
        for key, lease in tuple(self.leases.items()):
            if key in keep:
                continue
            location = self.memory.location(*key)
            if not location:
                continue
            current = self.memory.read(lease['address'], len(lease['last']))
            if current is None:
                continue
            if location[0] != lease['address'] or location[2] != lease['signature'] or current != lease['last']:
                self.leases.pop(key)
            elif self.memory.write_bytes(lease['address'], lease['original'], restoring=True):
                self.leases.pop(key)
        self.blocked.intersection_update(keep)

class ExternalGeometry:

    @staticmethod
    def valid(values, count=3, limit=10000000):
        return isinstance(values, (list, tuple)) and len(values) == count and all(type(value) in (float, int) and math.isfinite(value) and abs(value) <= limit for value in values)

    @staticmethod
    def add(left, right):
        return tuple(a + b for a, b in zip(left, right))

    @staticmethod
    def subtract(left, right):
        return tuple(a - b for a, b in zip(left, right))

    @staticmethod
    def scale(value, factor):
        return tuple(component * factor for component in value)

    @staticmethod
    def dot(left, right):
        return sum(a * b for a, b in zip(left, right))

    @staticmethod
    def distance(left, right):
        return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right)))

    @staticmethod
    def unit(value):
        length = math.sqrt(ExternalGeometry.dot(value, value))
        return ExternalGeometry.scale(value, 1 / length) if length > 0.000001 else None

    @staticmethod
    def cross(left, right):
        return (left[1] * right[2] - left[2] * right[1], left[2] * right[0] - left[0] * right[2], left[0] * right[1] - left[1] * right[0])

    @staticmethod
    def transform(rotation, value, inverse=False):
        x, y, z = value
        if inverse:
            return (rotation[0] * x + rotation[3] * y + rotation[6] * z,
                rotation[1] * x + rotation[4] * y + rotation[7] * z,
                rotation[2] * x + rotation[5] * y + rotation[8] * z)
        return (rotation[0] * x + rotation[1] * y + rotation[2] * z,
            rotation[3] * x + rotation[4] * y + rotation[5] * z,
            rotation[6] * x + rotation[7] * y + rotation[8] * z)

    @staticmethod
    def rotation_valid(rotation):
        return ExternalGeometry.valid(rotation, 9, 1.01) and all(0.8 <= sum(rotation[row * 3 + column] ** 2 for column in range(3)) <= 1.2 for row in range(3))

    @staticmethod
    def clip_position(matrix, position):
        if not ExternalGeometry.valid(matrix, 16) or not ExternalGeometry.valid(position):
            return None
        return ExternalGeometry._clip_position(matrix, position)

    @staticmethod
    def _clip_position(matrix, position):
        x, y, z = position
        return (matrix[0] * x + matrix[1] * y + matrix[2] * z + matrix[3],
            matrix[4] * x + matrix[5] * y + matrix[6] * z + matrix[7],
            matrix[12] * x + matrix[13] * y + matrix[14] * z + matrix[15])

    @staticmethod
    def project(matrix, position, size, bounded=True):
        clip = ExternalGeometry.clip_position(matrix, position)
        if not clip or clip[2] < 0.001 or size[0] <= 0 or size[1] <= 0:
            return None
        x, y = clip[0] / clip[2], clip[1] / clip[2]
        if bounded and (abs(x) > 1 or abs(y) > 1):
            return None
        return ((x + 1) * size[0] * 0.5, (1 - y) * size[1] * 0.5)

    @staticmethod
    def clip_line(start, end, size):
        if not ExternalGeometry.valid(start, 2, 1000000000) or not ExternalGeometry.valid(end, 2, 1000000000):
            return None
        dx, dy = end[0] - start[0], end[1] - start[1]
        low, high = 0.0, 1.0
        for direction, distance in ((-dx, start[0]), (dx, size[0] - start[0]), (-dy, start[1]), (dy, size[1] - start[1])):
            if abs(direction) < 0.000001:
                if distance < 0:
                    return None
                continue
            ratio = distance / direction
            if direction < 0:
                low = max(low, ratio)
            else:
                high = min(high, ratio)
            if low > high:
                return None
        return ((start[0] + low * dx, start[1] + low * dy), (start[0] + high * dx, start[1] + high * dy))

    @staticmethod
    def edge(matrix, start, end, size):
        a, b = ExternalGeometry.clip_position(matrix, start), ExternalGeometry.clip_position(matrix, end)
        return ExternalGeometry.clip_edge(a, b, size)

    @staticmethod
    def clip_edge(a, b, size):
        if not a or not b or max(a[2], b[2]) < 0.001:
            return None
        if min(a[2], b[2]) < 0.001:
            t = (0.001 - a[2]) / (b[2] - a[2])
            near = tuple(left + t * (right - left) for left, right in zip(a, b))
            a, b = (near, b) if a[2] < 0.001 else (a, near)
        points = tuple(((item[0] / item[2] + 1) * size[0] / 2, (1 - item[1] / item[2]) * size[1] / 2) for item in (a, b))
        return ExternalGeometry.clip_line(*points, size)

    @staticmethod
    def corners(part):
        rotation = part['rotation']
        x, y, z = part['position']
        half_x, half_y, half_z = (component * 0.5 for component in part['size'])
        result = []
        for index in range(8):
            dx = half_x if index & 1 else -half_x
            dy = half_y if index & 2 else -half_y
            dz = half_z if index & 4 else -half_z
            result.append((x + (rotation[0] * dx + rotation[1] * dy + rotation[2] * dz),
                y + (rotation[3] * dx + rotation[4] * dy + rotation[5] * dz),
                z + (rotation[6] * dx + rotation[7] * dy + rotation[8] * dz)))
        return tuple(result)

    @staticmethod
    def body_corners(parts):
        root = parts.get('HumanoidRootPart') or parts.get('Torso') or parts.get('UpperTorso') or parts.get('Head')
        if not root:
            return ()
        local = [ExternalGeometry.transform(root['rotation'], ExternalGeometry.subtract(point, root['position']), True) for part in parts.values() for point in ExternalGeometry.corners(part)]
        minimum = tuple(min(point[axis] for point in local) for axis in range(3))
        maximum = tuple(max(point[axis] for point in local) for axis in range(3))
        return tuple(ExternalGeometry.add(root['position'], ExternalGeometry.transform(root['rotation'], tuple(maximum[axis] if index & (1 << axis) else minimum[axis] for axis in range(3)))) for index in range(8))

    @staticmethod
    def box(matrix, corners, size):
        lines = ExternalGeometry.box_edges(matrix, corners, size)
        return ExternalGeometry.box_bounds(lines)

    @staticmethod
    def box_edges(matrix, corners, size):
        if len(corners) != 8 or not ExternalGeometry.valid(matrix, 16):
            return ()
        clips = tuple(ExternalGeometry._clip_position(matrix, point) if ExternalGeometry.valid(point) else None for point in corners)
        return tuple(line for first, second in EXTERNAL_BOX_EDGES if (line := ExternalGeometry.clip_edge(clips[first], clips[second], size)))

    @staticmethod
    def box_bounds(lines):
        points = [point for line in lines for point in line]
        if not points:
            return None
        bounds = (min(point[0] for point in points), min(point[1] for point in points), max(point[0] for point in points), max(point[1] for point in points))
        return bounds if bounds[2] - bounds[0] >= 2 and bounds[3] - bounds[1] >= 2 else None

    @staticmethod
    def ray_box(origin, target, part):
        start = ExternalGeometry.transform(part['rotation'], ExternalGeometry.subtract(origin, part['position']), True)
        direction = ExternalGeometry.transform(part['rotation'], ExternalGeometry.subtract(target, origin), True)
        low, high = 0.0, 1.0
        for axis in range(3):
            half = part['size'][axis] / 2
            if abs(direction[axis]) < 0.000001:
                if abs(start[axis]) > half:
                    return None
                continue
            first, second = sorted(((-half - start[axis]) / direction[axis], (half - start[axis]) / direction[axis]))
            low, high = max(low, first), min(high, second)
            if low > high:
                return None
        return low if high >= 0.001 and low <= 0.999 else None

    @staticmethod
    def visible(origin, target, obstacles):
        return all(ExternalGeometry.ray_box(origin, target, obstacle) is None for obstacle in obstacles)

    @staticmethod
    def predict(position, velocity, camera, settings):
        if not settings['prediction']:
            return position
        travel = min(2.0, ExternalGeometry.distance(camera, position) / settings['projectile_speed']) if settings['projectile_speed'] > 0 else 0.0
        result = tuple(position[axis] + velocity[axis] * (travel + (settings['lead_y'] if axis == 1 else settings['lead_x'])) for axis in range(3))
        return (result[0], result[1] + 0.5 * settings['drop'] * travel ** 2, result[2])

    @staticmethod
    def look_at(camera, target):
        forward = ExternalGeometry.unit(ExternalGeometry.subtract(target, camera))
        if forward is None:
            return None
        right = ExternalGeometry.unit(ExternalGeometry.cross(forward, (0.0, 1.0, 0.0)))
        if right is None:
            right = ExternalGeometry.unit(ExternalGeometry.cross(forward, (0.0, 0.0, 1.0)))
        up = ExternalGeometry.cross(right, forward)
        return tuple((right, up, ExternalGeometry.scale(forward, -1))[column][row] for row in range(3) for column in range(3))

    @staticmethod
    def smooth_rotation(current, target, amount):
        mixed = tuple(a + amount * (b - a) for a, b in zip(current, target))
        right = ExternalGeometry.unit((mixed[0], mixed[3], mixed[6]))
        back = ExternalGeometry.unit((mixed[2], mixed[5], mixed[8]))
        if right is None or back is None:
            return target
        up = ExternalGeometry.unit(ExternalGeometry.cross(back, right))
        if up is None:
            return target
        right = ExternalGeometry.cross(up, back)
        return tuple((right, up, back)[column][row] for row in range(3) for column in range(3))

class ExternalPlayerCache:

    def __init__(self, memory):
        self.memory = memory
        self.roots = {}
        self.root_at = -math.inf
        self.players = ()
        self.metadata = {}
        self.obstacles = ()
        self.walls_at = -math.inf
        self.visibility = {}

    def character(self, player, roots, now, npc=False):
        memory = self.memory
        character = player if npc else memory.field(player, 'Player', 'ModelInstance')
        if memory.class_name(character) != 'Model':
            self.metadata.pop(player, None)
            return None
        cached = self.metadata.get(player)
        if cached and cached['character'] == character and now - cached['updated'] < 0.75:
            return cached
        children = tuple(memory.all_children(character))
        humanoid = next((child for child in children if memory.class_name(child) == 'Humanoid'), 0)
        if not humanoid:
            return None
        parts = {}
        tools = []
        shield = False
        for child in children:
            kind = memory.class_name(child)
            name = memory.name(child)
            if name in EXTERNAL_BODY_PARTS and kind in EXTERNAL_PART_CLASSES:
                parts[name] = child
            elif kind == 'Tool':
                tools.append(name)
            elif kind == 'ForceField':
                shield = True
        team = memory.field(player, 'Player', 'Team') if not npc else 0
        display_offset = memory.offset('Player', 'DisplayName')
        name = memory.name(player)
        display = memory.text(player + display_offset) if not npc and display_offset is not None else ''
        cached = {'id': -character if npc else player, 'address': player, 'character': character,
                'humanoid': humanoid, 'name': name, 'display': display or name,
                'user_id': memory.field(player, 'Player', 'UserId') if not npc else 0,
                'team': team, 'team_name': memory.name(team) if team else 'Neutral',
                'parts': parts, 'tools': tuple(tools), 'shield': shield, 'npc': npc, 'updated': now}
        self.metadata[player] = cached
        return cached

    def walls(self, roots, characters, camera, now):
        memory = self.memory
        if now - self.walls_at < 0.75:
            return self.obstacles
        self.walls_at = now
        mask = memory.offset('PrimitiveFlags', 'CanQuery') or memory.offset('PrimitiveFlags', 'CanCollide')
        if mask is None or memory.offset('Primitive', 'Flags') is None:
            self.obstacles = ()
            return ()
        queue = deque((child, 0) for child in memory.children(roots['workspace'], 512))
        obstacles = []
        seen = set(characters)
        deadline = time.monotonic() + 0.035
        while queue and len(seen) < 2048 and len(obstacles) < 512 and time.monotonic() < deadline:
            address, depth = queue.popleft()
            if address in seen:
                continue
            seen.add(address)
            kind = memory.class_name(address)
            if kind in EXTERNAL_PART_CLASSES:
                part = memory.part(address)
                transparency = memory.field(address, 'BasePart', 'Transparency', 'f', 0.0)
                if part and part['flags'] & mask and math.isfinite(transparency) and transparency < 0.95 and ExternalGeometry.distance(camera, part['position']) < 3000 + max(part['size']):
                    obstacles.append(part)
            elif kind in ('Folder', 'Model', 'WorldModel') and depth < 5:
                queue.extend((child, depth + 1) for child in memory.children(address, 128))
        self.obstacles = tuple(obstacles)
        return self.obstacles

    def frame(self, settings, now):
        memory = self.memory
        if now - self.root_at >= 0.75 or not self.roots:
            roots = memory.roots()
            if self.roots and roots['datamodel'] != self.roots['datamodel']:
                memory.journal.restore()
                self.metadata.clear()
                self.visibility.clear()
                self.walls_at = -math.inf
            self.roots = roots
            self.root_at = now
            self.players = tuple(child for child in memory.all_children(roots['players']) if memory.class_name(child) == 'Player')
        roots = self.roots
        loaded = memory.field(roots['datamodel'], 'DataModel', 'GameLoaded', 'B', None) if memory.offset('DataModel', 'GameLoaded') is not None else None
        if loaded not in (0, 1):
            loaded = int(bool(roots['camera']))
        if not loaded or not roots['camera']:
            self.root_at = -math.inf
            raise ValueError('Roblox game loading' if not loaded else 'Camera not ready')
        matrix_offset = memory.offset('VisualEngine', 'ViewMatrix')
        raw = memory.read(roots['visual'] + matrix_offset, 64)
        matrix = struct.unpack('<16f', raw) if raw else ()
        camera_position_offset = memory.offset('Camera', 'Position')
        camera_rotation_offset = memory.offset('Camera', 'Rotation')
        camera_position_raw = memory.read(roots['camera'] + camera_position_offset, 12)
        camera_rotation_raw = memory.read(roots['camera'] + camera_rotation_offset, 36)
        camera_position = struct.unpack('<3f', camera_position_raw) if camera_position_raw else ()
        camera_rotation = struct.unpack('<9f', camera_rotation_raw) if camera_rotation_raw else ()
        if not ExternalGeometry.valid(matrix, 16) or not any(matrix) or not ExternalGeometry.valid(camera_position) or not ExternalGeometry.rotation_valid(camera_rotation):
            self.root_at = -math.inf
            raise ValueError('Camera snapshot unavailable')
        player_entries = [(player, False) for player in sorted(self.players, key=lambda address: address != roots['local_player'])]
        if settings['esp']['npcs']:
            characters = {memory.field(player, 'Player', 'ModelInstance') for player in self.players}
            player_entries.extend((child, True) for child in memory.all_children(roots['workspace'])
                if memory.class_name(child) == 'Model' and child not in characters)
        entities = []
        local = None
        for player, npc in player_entries:
            metadata = self.character(player, roots, now, npc)
            if not metadata:
                continue
            health = memory.field(metadata['humanoid'], 'Humanoid', 'Health', 'f', math.nan)
            maximum = memory.field(metadata['humanoid'], 'Humanoid', 'MaxHealth', 'f', math.nan)
            if not math.isfinite(health) or not math.isfinite(maximum) or not 0 <= health <= 10000000 or not 0 < maximum <= 10000000:
                continue
            parts = {name: part for name, address in metadata['parts'].items() if (part := memory.part(address)) and max(part['size']) <= 200}
            root = parts.get('HumanoidRootPart') or parts.get('Torso') or parts.get('UpperTorso') or parts.get('Head')
            if not root:
                continue
            entity = {key: value for key, value in metadata.items() if key not in ('updated', 'parts')}
            entity.update(parts=parts, health=health, max_health=maximum, position=root['position'], velocity=root['velocity'],
                          corners=ExternalGeometry.body_corners(parts), distance=ExternalGeometry.distance(camera_position, root['position']))
            if player == roots['local_player'] and not npc:
                local = entity
            else:
                entities.append(entity)
        live_addresses = {entry['address'] for entry in entities}
        if local:
            live_addresses.add(local['address'])
        self.metadata = {address: entry for address, entry in self.metadata.items() if address in live_addresses}
        occlusion = settings['aim']['wall_check'] or settings['trigger']['wall_check'] or settings['esp']['visible_only']
        available = memory.offset('Primitive', 'Flags') is not None and memory.offset('PrimitiveFlags', 'CanQuery') is not None
        obstacles = self.walls(roots, {entry['character'] for entry in (*entities, *((local,) if local else ()))}, camera_position, now) if occlusion and available else ()
        for entity in entities:
            entity['same_team'] = bool(local and local['team'] and entity['team'] == local['team'])
            entity['ignored'] = entity['user_id'] in settings['ignored']
            target = entity['parts'].get('Head') or next(iter(entity['parts'].values()))
            previous = self.visibility.get(entity['id'])
            if occlusion and available and (previous is None or now - previous[0] >= 0.1):
                previous = (now, ExternalGeometry.visible(camera_position, target['position'], obstacles))
                self.visibility[entity['id']] = previous
            entity['visible'] = previous[1] if occlusion and available and previous else not occlusion
        self.visibility = {entity['id']: self.visibility[entity['id']] for entity in entities if entity['id'] in self.visibility}
        return {'created': now, 'matrix': matrix, 'camera_position': camera_position, 'camera_rotation': camera_rotation,
                'roots': dict(roots), 'entities': tuple(entities), 'local': local, 'occlusion_available': available,
                'obstacles': len(obstacles), 'version': memory.profile['version']}

class ExternalTargeting:

    @staticmethod
    def eligible(entity, settings, minimum=1):
        return not entity.get('ignored') and entity['health'] >= minimum and entity['health'] > 0 and entity['distance'] <= settings['max_distance'] and not (settings['team_check'] and entity['same_team']) and not (settings.get('wall_check') and not entity['visible']) and not (settings.get('forcefield_check') and entity['shield'])

    @staticmethod
    def choose(snapshot, settings, size, cursor, sticky=0, selected=0):
        center = cursor if settings['center'] == 'cursor' else (size[0] / 2, size[1] / 2)
        candidates = []
        for entity in snapshot['entities']:
            if not ExternalTargeting.eligible(entity, settings, settings['min_health']):
                continue
            if settings['priority'] == 'selected' and entity['id'] != selected:
                continue
            parts = entity['parts']
            names = ('Head',) if settings['part'] == 'Head' else ('UpperTorso', 'Torso', 'LowerTorso') if settings['part'] == 'Torso' else ('HumanoidRootPart', 'Torso', 'UpperTorso') if settings['part'] == 'Root' else tuple(parts)
            choices = []
            for name in names:
                part = parts.get(name)
                if not part:
                    continue
                position = ExternalGeometry.predict(part['position'], part['velocity'], snapshot['camera_position'], settings)
                point = ExternalGeometry.project(snapshot['matrix'], position, size)
                if point:
                    distance = ExternalGeometry.distance(point, center)
                    if distance <= settings['fov']:
                        choices.append((distance, name, point, position))
                if settings['part'] != 'Closest' and choices:
                    break
            if not choices:
                continue
            distance, part_name, point, position = min(choices, key=lambda item: item[0])
            score = entity['distance'] if settings['priority'] == 'distance' else entity['health'] if settings['priority'] == 'health' else distance
            target = {'id': entity['id'], 'name': entity['display'], 'part': part_name, 'point': point, 'world': position, 'center': center}
            if settings['sticky'] and entity['id'] == sticky:
                return target
            candidates.append((score, target))
        return min(candidates, key=lambda entry: entry[0])[1] if candidates else None

    @staticmethod
    def trigger(snapshot, settings, size, cursor):
        for entity in sorted(snapshot['entities'], key=lambda item: item['distance']):
            if not ExternalTargeting.eligible(entity, settings):
                continue
            bounds = ExternalGeometry.box(snapshot['matrix'], entity['corners'], size)
            if not bounds or not bounds[0] <= cursor[0] <= bounds[2] or not bounds[1] <= cursor[1] <= bounds[3]:
                continue
            parts = (entity['parts']['Head'],) if settings['head_only'] and 'Head' in entity['parts'] else () if settings['head_only'] else entity['parts'].values()
            for part in parts:
                bounds = ExternalGeometry.box(snapshot['matrix'], ExternalGeometry.corners(part), size)
                if bounds and bounds[0] <= cursor[0] <= bounds[2] and bounds[1] <= cursor[1] <= bounds[3]:
                    return entity['id']
        return 0

class ExternalActivation:

    def __init__(self):
        self.previous = {}
        self.toggled = {}

    def active(self, name, settings, down, focused):
        previous = self.previous.get(name, False)
        self.previous[name] = bool(down)
        if not focused or not settings['enabled']:
            self.toggled[name] = False
            return False
        if settings['key_mode'] == 'hold':
            return bool(down)
        if down and not previous:
            self.toggled[name] = not self.toggled.get(name, False)
        return self.toggled.get(name, False)

EXPLORER_PAGE = 256

def empty_external_explorer():
    return {'root': 0, 'address': 0, 'parent': 0, 'name': 'Workspace', 'path': 'Workspace',
        'items': ({'address': 0, 'parent': 0, 'name': 'Workspace', 'class': 'Workspace',
            'depth': 0, 'expanded': False, 'count': 0, 'placeholder': True},),
        'selected': 0, 'properties': (), 'message': 'Waiting for Roblox', 'count': 0}

class ExternalExplorerTree:

    def __init__(self, memory, root):
        self.memory = memory
        self.root = root
        self.address = root
        self.selected = 0
        self.properties = ()
        self.nodes = {}
        self.allowed = set()
        self.message = ''
        item = memory.instance(root)
        if item and item['class'] == 'DataModel':
            self._remember(item)
        else:
            self.address = 0

    def _remember(self, item):
        address = item['address']
        previous = self.nodes.get(address)
        self.nodes[address] = {**item, 'count': self.memory.child_count(address),
            'children': previous['children'] if previous else (), 'cursor': previous['cursor'] if previous else 0,
            'expanded': previous['expanded'] if previous else False, 'loaded': previous['loaded'] if previous else False}
        self.allowed.add(address)
        return True

    def known(self, address):
        if type(address) is not int or address not in self.allowed:
            return False
        current = address
        seen = set()
        while current:
            node = self.nodes.get(current)
            item = self.memory.instance(current) if node else None
            if not item or current in seen or item['class'] != node['class'] or item['parent'] != node['parent']:
                return False
            if current == self.root:
                return item['class'] == 'DataModel'
            seen.add(current)
            current = node['parent']
        return False

    def _discard(self, address):
        pending = [address]
        removed = set()
        while pending:
            current = pending.pop()
            if current in removed:
                continue
            node = self.nodes.pop(current, None)
            if node:
                removed.add(current)
                pending.extend(node['children'])
        self.allowed.difference_update(removed)
        if self.selected in removed:
            self.selected = 0
            self.properties = ()
        if self.address in removed:
            self.address = self.root if self.root in self.nodes else 0

    def _load(self, address, more=False, refresh=False):
        node = self.nodes[address]
        start = node['cursor'] if more else 0
        target = max(EXPLORER_PAGE, node['cursor']) if refresh else start + EXPLORER_PAGE
        found = []
        cursor = start
        total = node['count']
        while cursor < target:
            take = min(EXPLORER_PAGE, target - cursor)
            total, next_cursor, children = self.memory.child_page(address, cursor, take)
            for index, child in children:
                item = self.memory.instance(child)
                if item and item['parent'] == address and child != self.root:
                    found.append((index, item))
            if next_cursor <= cursor:
                if cursor < total:
                    self.message = 'Could not read branch'
                break
            cursor = next_cursor
            if cursor >= total:
                break
        previous = node['children']
        if not more:
            discovered = {item['address'] for index, item in found}
            for child in previous:
                if child not in discovered:
                    self._discard(child)
        children = list(previous) if more else []
        child_addresses = set(children)
        for index, item in found:
            child = item['address']
            existing = self.nodes.get(child)
            if existing and (existing['parent'] != address or existing['class'] != item['class']):
                if existing['parent'] != address:
                    continue
                self._discard(child)
            if child == address:
                continue
            self._remember(item)
            if child not in child_addresses:
                children.append(child)
                child_addresses.add(child)
        node.update(children=tuple(children), cursor=min(cursor, total), count=total, expanded=True, loaded=True)

    def expand(self, address=0, expanded=True, more=False):
        address = address or self.root
        if not self.known(address):
            return False
        self.message = ''
        node = self.nodes[address]
        self.address = address
        if not expanded:
            for child in node['children']:
                self._discard(child)
            node.update(children=(), cursor=0, expanded=False, loaded=False)
        elif more or not node['loaded']:
            self._load(address, more=more)
        else:
            node['expanded'] = True
        return True

    def inspect(self, address):
        if not self.known(address):
            if address == self.selected:
                self.selected = 0
                self.properties = ()
            return False
        self.selected = address
        self.properties = tuple(self.memory.properties(address))
        return True

    def refresh(self):
        self.message = ''
        pending = [self.root]
        seen = set()
        while pending:
            address = pending.pop()
            node = self.nodes.get(address)
            if not node or address in seen:
                continue
            seen.add(address)
            if not self.known(address):
                self._discard(address)
                continue
            item = self.memory.instance(address)
            if not item:
                self._discard(address)
                continue
            self._remember(item)
            node = self.nodes[address]
            if node['expanded']:
                self._load(address, refresh=True)
                pending.extend(reversed(node['children']))
        if self.selected:
            self.inspect(self.selected)

    def snapshot(self):
        items = []
        pending = [(self.root, 0, False)]
        seen = set()
        while pending:
            address, depth, more = pending.pop()
            node = self.nodes.get(address)
            if not node:
                continue
            if more:
                items.append({'address': address, 'depth': depth, 'load_more': True,
                    'remaining': max(0, node['count'] - node['cursor'])})
                continue
            if address in seen:
                continue
            seen.add(address)
            items.append({key: node[key] for key in ('address', 'name', 'class', 'parent', 'expanded', 'count')} | {'depth': depth})
            if node['expanded']:
                if node['cursor'] < node['count']:
                    pending.append((address, depth + 1, True))
                pending.extend((child, depth + 1, False) for child in reversed(node['children']))
        current = self.nodes.get(self.address, {})
        path = []
        address = self.selected or self.address
        path_seen = set()
        while address not in path_seen:
            node = self.nodes.get(address)
            if not node:
                break
            path_seen.add(address)
            path.append(node['name'])
            if address == self.root:
                break
            address = node['parent']
        return {'root': self.root, 'address': self.address, 'name': current.get('name', 'Waiting for DataModel'),
            'parent': current.get('parent', 0) if current.get('parent') in self.allowed else 0,
            'path': ' / '.join(reversed(path)), 'items': tuple(items), 'selected': self.selected,
            'properties': self.properties, 'message': self.message, 'count': len(self.nodes)}

class ExternalLuaBridge:

    def __init__(self):
        self.jobs = {}
        self.pending = deque()
        self.lock = threading.Lock()

    def enqueue(self, values):
        values = validate_lua_call(values, internal=True)
        with self.lock:
            if len(self.pending) >= 64:
                raise ValueError('Lua bridge is busy')
            self.pending.append(values)

    def invalidate(self):
        for job in self.jobs.values():
            job['epoch'] = None

    def session(self, engine, snapshot, job):
        now = time.monotonic()
        self.jobs = {key: value for key, value in self.jobs.items() if now - value['at'] < 15}
        epoch = (engine.memory.process.pid, snapshot.get('version'), snapshot['roots'].get('datamodel'))
        if job not in self.jobs:
            if len(self.jobs) >= 8:
                raise ValueError('Lua job limit reached')
            self.jobs[job] = {'epoch': epoch, 'refs': {}, 'addresses': {}, 'at': now}
        current = self.jobs[job]
        if current['epoch'] != epoch:
            raise ValueError('Roblox session changed')
        current['at'] = now
        return current

    @staticmethod
    def instance(memory, job, address):
        if not address:
            return None
        item = memory.instance(address)
        if not item:
            raise ValueError('Lua instance unavailable')
        if address not in job['addresses']:
            if len(job['refs']) >= 4096:
                raise ValueError('Lua reference limit reached')
            ref = len(job['refs']) + 1
            job['addresses'][address] = ref
            job['refs'][ref] = address
        return {'kind': 'instance', 'ref': job['addresses'][address], 'name': item['name'], 'class': item['class']}

    @staticmethod
    def children(memory, address):
        result = []
        index = 0
        while True:
            total, following, page = memory.child_page(address, index, 512)
            if total > 4096:
                raise ValueError('Lua child limit reached')
            result.extend(pointer for position, pointer in page)
            if following >= total:
                return result
            if following <= index:
                raise ValueError('Lua children unavailable')
            index = following

    def find(self, memory, address, name, recursive):
        pending = deque(self.children(memory, address))
        seen = {address}
        while pending:
            address = pending.popleft()
            if address in seen:
                continue
            seen.add(address)
            if len(seen) > 4096:
                raise ValueError('Lua search limit reached')
            if memory.name(address) == name:
                return address
            if recursive:
                pending.extend(self.children(memory, address))
                if len(pending) + len(seen) > 8192:
                    raise ValueError('Lua search limit reached')
        return 0

    @staticmethod
    def property_name(kind, name):
        if name == 'WalkSpeed':
            name = 'Walkspeed'
        if kind in EXTERNAL_PART_CLASSES:
            name = 'AssemblyLinearVelocity' if name == 'Velocity' else name
            return 'Primitive.' + name
        return ('World' if kind == 'Workspace' else kind) + '.' + name

    def get(self, memory, job, address, key):
        item = memory.instance(address)
        if not item:
            raise ValueError('Lua instance unavailable')
        if key in ('Name', 'ClassName'):
            return item['name' if key == 'Name' else 'class']
        if key == 'Parent':
            return self.instance(memory, job, item['parent'])
        references = {('Players', 'LocalPlayer'): ('Player', 'LocalPlayer'), ('Player', 'Character'): ('Player', 'ModelInstance'),
            ('Player', 'Team'): ('Player', 'Team'), ('Model', 'PrimaryPart'): ('Model', 'PrimaryPart'),
            ('Workspace', 'CurrentCamera'): ('Workspace', 'CurrentCamera'), ('DataModel', 'Workspace'): ('DataModel', 'Workspace'),
            ('Camera', 'CameraSubject'): ('Camera', 'CameraSubject'), ('Humanoid', 'RootPart'): ('Humanoid', 'HumanoidRootPart')}
        reference = references.get((item['class'], key))
        if reference:
            if memory.offset(*reference) is None:
                raise ValueError('Lua property unavailable')
            return self.instance(memory, job, memory.field(address, *reference))
        if item['class'] == 'DataModel' and key in ('PlaceId', 'GameId', 'CreatorId') or item['class'] == 'Player' and key == 'UserId':
            if memory.offset(item['class'], key) is None:
                raise ValueError('Lua property unavailable')
            value = memory.field(address, item['class'], key, default=None)
            if value is None:
                raise ValueError('Lua property unreadable')
            return value
        if item['class'] in EXTERNAL_PART_CLASSES and key == 'CanCollide':
            mask = memory.offset('PrimitiveFlags', 'CanCollide')
            target = memory.field(address, 'BasePart', 'Primitive')
            value = memory.field(target, 'Primitive', 'Flags', 'B', None)
            if mask is None or value is None:
                raise ValueError('Lua property unreadable')
            return bool(value & mask)
        field = self.property_name(item['class'], key)
        for prop in memory.properties(address):
            if prop['field'] == field:
                if field in ('Lighting.GlobalShadows',):
                    return bool(prop['value'])
                if isinstance(prop['value'], list):
                    return {'kind': 'color3' if field in ('Lighting.Ambient', 'Lighting.OutdoorAmbient') else 'vector3', 'value': prop['value']}
                return prop['value']
        child = self.find(memory, address, key, False)
        if child:
            return self.instance(memory, job, child)
        raise ValueError('Unsupported Lua property: ' + key)

    def set(self, engine, job, address, key, args, context, settings):
        memory = engine.memory
        if not settings['world']['writes'] or not (context['focused'] or context.get('editing')) or not memory.write_enabled:
            raise ValueError('Lua writes unavailable')
        item = memory.instance(address)
        if not item:
            raise ValueError('Lua instance unavailable')
        field = self.property_name(item['class'], key)
        value = args[0] if len(args) == 1 else args
        if item['class'] in EXTERNAL_PART_CLASSES and key == 'CanCollide':
            if type(value) is not bool:
                raise ValueError('Boolean value required')
            mask = memory.offset('PrimitiveFlags', 'CanCollide')
            target = memory.field(address, 'BasePart', 'Primitive')
            current = memory.field(target, 'Primitive', 'Flags', 'B', None)
            if mask is None or current is None:
                raise ValueError('Lua property unreadable')
            field = 'Primitive.Flags'
            value = current | mask if value else current & ~mask
        elif field == 'Camera.FieldOfView' and type(value) in (int, float):
            value = math.radians(value)
        elif field == 'Lighting.ClockTime' and type(value) in (int, float):
            value = round(value * 3600000000)
        elif field == 'Lighting.GlobalShadows':
            if type(value) is not bool:
                raise ValueError('Boolean value required')
            value = int(value)
        elif field == 'Camera.CameraSubject':
            if type(value) is not int or value not in job['refs']:
                raise ValueError('Instance value required')
            value = job['refs'][value]
        if field not in EXTERNAL_WRITE_RULES or item['class'] not in EXTERNAL_WRITE_RULES[field][1]:
            raise ValueError('Unsupported Lua property: ' + key)
        if any(type(component) not in (int, float) for component in (value if isinstance(value, list) else [value])):
            raise ValueError('Numeric value required')
        if (address, field) not in engine.manual and len(engine.manual) >= 4096:
            raise ValueError('Lua write limit reached')
        if not memory.journal.apply(address, field, value):
            raise ValueError('Lua property write failed')
        engine.manual.add((address, field))
        location = memory.location(address, field)
        prepared = memory.prepare(address, field, value)
        if not location or not prepared or memory.read(location[0], len(prepared[1])) != prepared[1]:
            raise ValueError('Lua write verification failed')
        return True

    def call(self, engine, snapshot, context, settings, values):
        if values['expires'] < time.time():
            raise ValueError('Lua request expired')
        if values['op'] == 'release':
            self.jobs.pop(values['job'], None)
            return None
        if snapshot.get('state') != 'ready' or engine.memory is None or engine.cache is None:
            raise ValueError('Roblox is not connected')
        if not engine.memory.process.alive() or engine.memory.profile['version'] != engine.memory.process.identity.get('version', '').lower():
            raise ValueError('Roblox session changed')
        job = self.session(engine, snapshot, values['job'])
        memory = engine.memory
        key, args, op = values['key'], values['args'], values['op']
        if op == 'root':
            root = {'game': 'datamodel', 'workspace': 'workspace'}.get(key)
            if root is None:
                raise ValueError('Invalid Lua root')
            return self.instance(memory, job, snapshot['roots'].get(root, 0))
        address = job['refs'].get(values['ref'])
        if address is None:
            raise ValueError('Lua reference expired')
        if op == 'get':
            return self.get(memory, job, address, key)
        if op == 'set':
            if not args:
                raise ValueError('Lua value required')
            return self.set(engine, job, address, key, args, context, settings)
        if op == 'children':
            return [self.instance(memory, job, child) for child in self.children(memory, address)]
        if op == 'parent':
            return self.get(memory, job, address, 'Parent')
        if op == 'service':
            if memory.class_name(address) != 'DataModel':
                raise ValueError('DataModel receiver required')
            for child in self.children(memory, address):
                if memory.class_name(child) == key:
                    return self.instance(memory, job, child)
            raise ValueError('Roblox service unavailable: ' + key)
        if op == 'find':
            return self.instance(memory, job, self.find(memory, address, key, bool(args and args[0])))
        raise ValueError('Invalid Lua operation')

    def drain(self, engine, snapshot, context, settings):
        with self.lock:
            pending = tuple(self.pending)
            self.pending.clear()
        for values in pending:
            try:
                result = {'ok': True, 'value': self.call(engine, snapshot, context, settings, values)}
            except (OSError, ValueError, TypeError, RuntimeError, OverflowError, struct.error) as error:
                result = {'ok': False, 'error': str(error)[:240] or 'Lua bridge failed'}
            if len(json.dumps(result, ensure_ascii=False).encode('utf-8')) > 524288:
                result = {'ok': False, 'error': 'Lua response too large'}
            try:
                atomic_json(engine.directory / 'external' / 'interface' / 'lua' / (values['request'] + '.json'),
                    {'session': engine.session, 'request': values['request'], 'created': time.time(), 'result': result}, indent=None)
            except OSError:
                pass

class ExternalEngine:

    def __init__(self, directory, config=None, process_factory=None, profiles=None, controller=None, memory_factory=None, session=''):
        self.directory = Path(directory)
        self.session = session if isinstance(session, str) and re.fullmatch('[a-f0-9]{32}', session) else ''
        self.config = ExternalSettings._validated(config or default_external_settings())
        self.profiles = profiles or ExternalProfileStore(directory)
        self.process_factory = process_factory or (lambda pid: AdvancedInjector(pid, lambda message: None, read_only=True))
        self.memory_factory = memory_factory or ExternalMemory
        self.controller = controller
        self.memory = None
        self.cache = None
        self.lock = threading.RLock()
        self.context = {'focused': False, 'inspect': False, 'pid': 0, 'size': (1, 1), 'cursor': (0, 0), 'blocked': True}
        self.current = {'state': 'waiting', 'message': 'Waiting for Roblox', 'entities': (), 'local': None,
            'explorer': empty_external_explorer()}
        self.commands = deque(maxlen=128)
        self.lua_bridge = ExternalLuaBridge()
        self.stop = threading.Event()
        self.thread = None
        self.retry_at = 0.0
        self.published_at = 0.0
        self.last_tick = 0.0
        self.activation = ExternalActivation()
        self.target = 0
        self.selected = 0
        self.trigger_target = 0
        self.trigger_since = 0.0
        self.trigger_at = -math.inf
        self.mouse_residual = (0.0, 0.0)
        self.manual = set()
        self.spectating = 0
        self.explorer_allowed = set()
        self.explorer_tree = None
        self.explorer = empty_external_explorer()
        self.last_version = ''
        self.profile_at = -math.inf
        self.loading_at = None
        self.loading_started_at = None
        self.loading_stage = ''
        self.explorer_updated = 0.0
        self.scene = None

    def configure(self, config):
        with self.lock:
            self.config = ExternalSettings._validated(config)

    def focus(self, **values):
        with self.lock:
            self.context.update(values)

    def snapshot(self):
        with self.lock:
            return self.current

    def _publish(self, state, now):
        with self.lock:
            changed = self.current.get('state') != state['state']
            self.current = state
        if changed or now - self.published_at >= 1:
            self.published_at = now
            try:
                atomic_json(self.directory / 'external' / 'status.json', {
                    'pid': os.getpid(), 'session': self.session, 'created': time.time(), 'state': state['state'], 'message': state['message'],
                    'players': len(state.get('entities', ())), 'version': state.get('version', ''),
                    'place_id': state.get('roots', {}).get('place_id', 0), 'writes': state.get('writes', False)})
            except OSError:
                pass

    def _profile(self, version, now, force=False, background=False):
        if background:
            return self.profiles.document(version, background=True)
        self._publish({'state': 'offsets', 'message': 'Downloading Roblox offsets', 'version': version,
            'entities': (), 'local': None, 'roots': {}, 'explorer': empty_external_explorer()}, now)
        return self.profiles.document(version, force=force)

    def command(self, action, **values):
        if action == 'lua_call':
            self.lua_bridge.enqueue(values)
            return
        if action not in ('refresh', 'select', 'explore', 'inspect', 'property', 'teleport', 'spectate', 'restore'):
            raise ValueError('Invalid external action')
        with self.lock:
            self.commands.append((action, values))

    def _reset_scene(self):
        self.lua_bridge.invalidate()
        self.explorer_allowed.clear()
        self.explorer_tree = None
        self.explorer = empty_external_explorer()
        self.manual.clear()
        self.spectating = self.selected = self.target = self.trigger_target = 0
        self.mouse_residual = (0.0, 0.0)
        self.activation.toggled.clear()
        self.scene = None

    def _detach(self):
        if self.memory:
            self.memory.close()
        self.memory = self.cache = None
        self.loading_at = self.loading_started_at = None
        self.loading_stage = ''
        self._reset_scene()

    def _explore(self, address=0, expanded=True, more=False):
        roots = self.cache.roots
        if self.explorer_tree is None or not self.explorer_tree.nodes:
            self.explorer_tree = ExternalExplorerTree(self.memory, roots['datamodel'])
            self.explorer_allowed = self.explorer_tree.allowed
        self.explorer_tree.expand(address, expanded=expanded, more=more)
        self.explorer = self.explorer_tree.snapshot()

    def _commands(self, commands, snapshot, context, settings):
        for action, values in commands:
            if action == 'refresh':
                self.cache.root_at = -math.inf
                self.cache.metadata.clear()
                if self.explorer_tree:
                    self.explorer_tree.refresh()
                    self.explorer = self.explorer_tree.snapshot()
            elif action == 'select':
                self.selected = values.get('id', 0) if any(entity['id'] == values.get('id') for entity in snapshot['entities']) else 0
            elif action == 'explore':
                self._explore(values.get('address', 0), expanded=values.get('expanded', True), more=values.get('more', False))
            elif action == 'inspect':
                address = values.get('address')
                if self.explorer_tree:
                    self.explorer_tree.inspect(address)
                    self.explorer = self.explorer_tree.snapshot()
            elif action == 'restore':
                self.memory.journal.restore()
                self.manual.clear()
                self.spectating = 0
            elif (context['focused'] or context.get('editing')) and settings['world']['writes']:
                if action == 'property':
                    address, field, value = values.get('address'), values.get('field', ''), values.get('value')
                    if not self.explorer_tree or not self.explorer_tree.known(address) or field not in EXTERNAL_WRITE_RULES:
                        continue
                    if field == 'Camera.FieldOfView':
                        value = math.radians(float(value))
                    elif field == 'Lighting.ClockTime':
                        value = round(float(value) * 3600000000)
                    elif EXTERNAL_WRITE_RULES[field][0] == 'B':
                        value = round(float(value))
                    if self.memory.journal.apply(address, field, value):
                        self.manual.add((address, field))
                    if self.explorer['selected'] == address:
                        self.explorer_tree.inspect(address)
                        self.explorer = self.explorer_tree.snapshot()
                elif action in ('teleport', 'spectate'):
                    target = next((entity for entity in snapshot['entities'] if entity['id'] == self.selected), None)
                    if target and action == 'spectate':
                        self.spectating = target['humanoid']
                    elif target and snapshot['local'] and not settings['world']['fly']:
                        root = snapshot['local']['parts'].get('HumanoidRootPart')
                        if root:
                            self.memory.journal.apply(root['address'], 'Primitive.Position', ExternalGeometry.add(target['position'], (3, 0, 0)), False)

    def _world(self, snapshot, settings, dt, blocked=False):
        memory = self.memory
        world = settings['world']
        local = snapshot['local']
        roots = snapshot['roots']
        active = set(self.manual)

        def apply(owner, field, value):
            if owner:
                active.add((owner, field))
                memory.journal.apply(owner, field, value)
        if local:
            if world['speed_enabled']:
                apply(local['humanoid'], 'Humanoid.Walkspeed', world['speed'])
            if world['jump_enabled']:
                use_power = memory.field(local['humanoid'], 'Humanoid', 'UseJumpPower', 'B', 1)
                apply(local['humanoid'], 'Humanoid.JumpPower' if use_power else 'Humanoid.JumpHeight', world['jump'] if use_power else min(100, world['jump']))
            if world['noclip']:
                mask = memory.offset('PrimitiveFlags', 'CanCollide')
                if mask is not None:
                    for part in local['parts'].values():
                        apply(part['address'], 'Primitive.Flags', part['flags'] & ~mask)
            root = local['parts'].get('HumanoidRootPart')
            if world['fly'] and root and self.controller and not blocked:
                direction = (0.0, 0.0, 0.0)
                rotation = snapshot['camera_rotation']
                right = (rotation[0], rotation[3], rotation[6])
                forward = (-rotation[2], -rotation[5], -rotation[8])
                for key, vector in ((87, forward), (83, ExternalGeometry.scale(forward, -1)), (68, right), (65, ExternalGeometry.scale(right, -1)), (32, (0, 1, 0)), (17, (0, -1, 0))):
                    if self.controller.key_down(key):
                        direction = ExternalGeometry.add(direction, vector)
                unit = ExternalGeometry.unit(direction)
                velocity = ExternalGeometry.scale(unit, world['fly_speed']) if unit else (0.0, 0.0, 0.0)
                memory.journal.apply(root['address'], 'Primitive.AssemblyLinearVelocity', velocity, False)
                if unit:
                    memory.journal.apply(root['address'], 'Primitive.Position', ExternalGeometry.add(root['position'], ExternalGeometry.scale(velocity, dt)), False)
        if world['gravity_enabled']:
            apply(roots['workspace'], 'World.Gravity', world['gravity'])
        if world['fov_enabled']:
            apply(roots['camera'], 'Camera.FieldOfView', math.radians(world['fov']))
        lighting = roots['lighting']
        if world['fullbright']:
            apply(lighting, 'Lighting.Brightness', 3.0)
            apply(lighting, 'Lighting.GlobalShadows', 0)
            apply(lighting, 'Lighting.Ambient', (1.0, 1.0, 1.0))
            apply(lighting, 'Lighting.OutdoorAmbient', (1.0, 1.0, 1.0))
        if world['fog_disabled']:
            apply(lighting, 'Lighting.FogStart', 100000.0)
            apply(lighting, 'Lighting.FogEnd', 100000.0)
        if world['time_enabled']:
            apply(lighting, 'Lighting.ClockTime', round(world['time'] * 3600000000))
        if world['hitbox']:
            for entity in snapshot['entities']:
                root = entity['parts'].get('HumanoidRootPart')
                if root and not entity['ignored'] and not entity['same_team'] and entity['health'] > 0:
                    apply(root['address'], 'Primitive.Size', (world['hitbox_size'],) * 3)
        if self.spectating and any(entity['humanoid'] == self.spectating for entity in snapshot['entities']):
            apply(roots['camera'], 'Camera.CameraSubject', self.spectating)
        else:
            self.spectating = 0
        memory.journal.restore(active)

    def _combat(self, snapshot, settings, context, now, dt):
        controller = self.controller
        active_focus = context['focused'] and not context['blocked'] and controller is not None
        aim = settings['aim']
        trigger = settings['trigger']
        aimed = self.activation.active('aim', aim, controller.key_down(aim['key']) if controller else False, active_focus)
        firing = self.activation.active('trigger', trigger, controller.key_down(trigger['key']) if controller else False, active_focus)
        target = ExternalTargeting.choose(snapshot, aim, context['size'], context['cursor'], self.target, self.selected) if aimed else None
        self.target = target['id'] if target else 0
        snapshot['target'] = target
        if target and aim['mode'] == 'mouse':
            amounts = (1 - (1 - 1 / aim['smooth_x']) ** (dt * 60), 1 - (1 - 1 / aim['smooth_y']) ** (dt * 60))
            delta = tuple((target['point'][axis] - target['center'][axis]) * amounts[axis] * aim['sensitivity'] + self.mouse_residual[axis] for axis in range(2))
            move = tuple(round(max(-100, min(100, component))) for component in delta)
            self.mouse_residual = tuple(max(-1, min(1, delta[axis] - move[axis])) for axis in range(2))
            if any(move):
                controller.move(*move)
        elif target and settings['world']['writes'] and aim['mode'] == 'camera':
            rotation = ExternalGeometry.look_at(snapshot['camera_position'], target['world'])
            if rotation:
                amount = 1 - (1 - 1 / max(aim['smooth_x'], aim['smooth_y'])) ** (dt * 60)
                self.memory.journal.apply(snapshot['roots']['camera'], 'Camera.Rotation', ExternalGeometry.smooth_rotation(snapshot['camera_rotation'], rotation, amount), False)
        else:
            self.mouse_residual = (0.0, 0.0)
        candidate = ExternalTargeting.trigger(snapshot, trigger, context['size'], context['cursor']) if firing else 0
        if candidate != self.trigger_target:
            self.trigger_target, self.trigger_since = candidate, now
        if candidate and now - self.trigger_since >= trigger['delay'] and now - self.trigger_at >= trigger['interval'] and not controller.key_down(1):
            if controller.click():
                self.trigger_at = now

    def tick(self, now=None):
        now = time.monotonic() if now is None else now
        with self.lock:
            settings = copy.deepcopy(self.config)
            context = dict(self.context)
            commands = tuple(self.commands)
            self.commands.clear()
        refresh = any(action == 'refresh' for action, values in commands)
        force_profile = refresh
        dt = max(0.001, min(0.05, now - self.last_tick))
        self.last_tick = now
        state = {'state': 'waiting', 'message': 'Waiting for Roblox', 'entities': (), 'local': None,
            'version': '', 'roots': {}, 'explorer': empty_external_explorer()}
        try:
            if self.memory and not self.memory.process.alive():
                self._detach()
            if refresh:
                self.retry_at = 0.0
                self.profile_at = -math.inf
                if self.cache:
                    self.cache.root_at = -math.inf
                    self.cache.metadata.clear()
                if self.memory:
                    self.memory.names.clear()
                    self.memory.classes.clear()
            if not settings['enabled'] or not context['focused'] and not context.get('inspect'):
                if self.memory:
                    self.memory.enable_writes(False)
                self.target = self.trigger_target = 0
                self.activation.active('aim', settings['aim'], self.controller.key_down(settings['aim']['key']) if self.controller else False, False)
                self.activation.active('trigger', settings['trigger'], self.controller.key_down(settings['trigger']['key']) if self.controller else False, False)
                state['state'] = 'paused' if self.memory else 'waiting'
            else:
                pid = context['pid']
                if self.memory and (self.memory.process.pid != pid or not self.memory.process.alive()):
                    self._detach()
                if self.memory and now - self.profile_at >= 30:
                    if force_profile:
                        self.memory.enable_writes(False)
                    profile = self._profile(self.last_version, now, force=force_profile,
                        background=not force_profile)
                    self.profile_at = now
                    force_profile = False
                    if profile != self.memory.profile:
                        self._detach()
                        self.retry_at = 0.0
                if self.memory is None:
                    if now < self.retry_at:
                        return
                    self.retry_at = now + 2
                    process = self.process_factory(pid)
                    try:
                        self.last_version = process.identity.get('version', '')
                        profile = self._profile(self.last_version, now, force=force_profile)
                        self.memory = self.memory_factory(process, profile)
                        self.profile_at = now
                    except Exception:
                        process.close()
                        raise
                    self.cache = ExternalPlayerCache(self.memory)
                if self.controller and hasattr(self.controller, 'set_target'):
                    self.controller.set_target(pid)
                writable = settings['world']['writes'] and (context['focused'] or context.get('editing', False))
                self.memory.background_writes = bool(context.get('editing'))
                self.memory.enable_writes(writable)
                state = self.cache.frame(settings, now)
                state.update(state='ready', message='Roblox connected', writes=self.memory.write_enabled, reads=self.memory.read_count, pid=self.memory.process.pid)
                if writable and not self.memory.write_enabled:
                    state.update(message='Could not access Roblox memory', write_error=True)
                scene = tuple(state['roots'][key] for key in ('datamodel', 'workspace', 'place_id', 'game_id'))
                if self.scene is not None and self.scene != scene:
                    self.memory.journal.restore()
                    self._reset_scene()
                    commands = ()
                self.scene = scene
                if self.explorer['address'] == 0:
                    self._explore()
                self._commands(commands, state, context, settings)
                if self.memory:
                    if self.memory.write_enabled:
                        self._world(state, settings, dt, context['blocked'])
                    self._combat(state, settings, context, now, dt)
                    if self.explorer['selected'] and now - self.explorer_updated >= 0.5:
                        self.explorer_updated = now
                        self.explorer_tree.inspect(self.explorer['selected'])
                        self.explorer = self.explorer_tree.snapshot()
                state['explorer'] = self.explorer
                state['selected'] = self.selected
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            if self.memory:
                self.memory.enable_writes(False)
            if self.cache:
                self.cache.root_at = -math.inf
            message = str(error).strip()[:240] or error_message(error)
            mismatch = isinstance(error, ValueError) and ('version mismatch' in message.lower() or message == 'Roblox version unavailable')
            loading = message in ('DataModel not ready', 'Roblox services not ready', 'Roblox game loading', 'Camera not ready')
            if loading:
                if self.loading_started_at is None:
                    self.loading_started_at = now
                if self.loading_at is None or self.loading_stage != message:
                    self.loading_at, self.loading_stage = now, message
                if now - self.loading_at >= 20 or now - self.loading_started_at >= 60:
                    loading = False
                    message = 'Roblox data unavailable: ' + message
            else:
                self.loading_at, self.loading_stage = None, ''
                self.loading_started_at = None
            state.update(state='mismatch' if mismatch else 'loading' if loading else 'error', message=message, version=self.last_version,
                entities=(), local=None, roots={}, explorer=empty_external_explorer())
        finally:
            self.lua_bridge.drain(self, state, context, settings)
        if state['state'] in ('ready', 'waiting', 'paused'):
            self.loading_at, self.loading_stage = None, ''
            self.loading_started_at = None
        self._publish(state, now)

    def start(self):
        if self.thread:
            return

        def run():
            try:
                while not self.stop.is_set():
                    started = time.monotonic()
                    self.tick(started)
                    with self.lock:
                        rate = 30 if self.context['focused'] else 10 if self.context.get('inspect') else 5
                    self.stop.wait(max(0.005, 1 / rate - (time.monotonic() - started)))
            except Exception as error:
                with self.lock:
                    self.current = {'state': 'error', 'message': error_message(error), 'entities': (), 'local': None,
                        'explorer': empty_external_explorer()}
                self.stop.set()
            finally:
                if self.memory:
                    self.memory.close()
                close = getattr(self.profiles, 'close', None)
                if close:
                    close()
        self.thread = threading.Thread(target=run, name='syntax-external-cache', daemon=True)
        self.thread.start()

    def shutdown(self):
        self.stop.set()
        self.profiles.cancel.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)
        elif self.memory:
            self.memory.close()
        close = getattr(self.profiles, 'close', None)
        if close:
            close()

_EXTERNAL_NATIVE = None

def external_windows_api():
    global _EXTERNAL_NATIVE
    if _EXTERNAL_NATIVE is not None:
        return _EXTERNAL_NATIVE
    from types import SimpleNamespace
    user, kernel = windows_api()
    gdi = ctypes.WinDLL('gdi32', use_last_error=True)
    callback = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
    hook_callback = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, ctypes.c_ssize_t)

    class WindowClass(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.UINT), ('style', wintypes.UINT), ('lpfnWndProc', callback),
            ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HANDLE),
            ('hIcon', wintypes.HANDLE), ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HANDLE),
            ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR), ('hIconSm', wintypes.HANDLE)]

    class Size(ctypes.Structure):
        _fields_ = [('cx', wintypes.LONG), ('cy', wintypes.LONG)]

    class WindowPosition(ctypes.Structure):
        _fields_ = [('window', wintypes.HWND), ('after', wintypes.HWND), ('x', ctypes.c_int),
            ('y', ctypes.c_int), ('width', ctypes.c_int), ('height', ctypes.c_int), ('flags', wintypes.UINT)]

    class BitmapHeader(ctypes.Structure):
        _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG), ('biHeight', wintypes.LONG),
            ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
            ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG), ('biYPelsPerMeter', wintypes.LONG),
            ('biClrUsed', wintypes.DWORD), ('biClrImportant', wintypes.DWORD)]

    class BitmapInfo(ctypes.Structure):
        _fields_ = [('header', BitmapHeader), ('colors', wintypes.DWORD * 1)]

    class Blend(ctypes.Structure):
        _fields_ = [('operation', wintypes.BYTE), ('flags', wintypes.BYTE), ('alpha', wintypes.BYTE), ('format', wintypes.BYTE)]

    class Mouse(ctypes.Structure):
        _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG), ('mouseData', wintypes.DWORD),
            ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]

    class InputUnion(ctypes.Union):
        _fields_ = [('mouse', Mouse), ('padding', ctypes.c_ubyte * 32)]

    class Input(ctypes.Structure):
        _anonymous_ = ('data',)
        _fields_ = [('type', wintypes.DWORD), ('data', InputUnion)]
    specifications = (
        (user, 'GetCursorPos', [ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
        (user, 'GetClientRect', [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        (user, 'GetWindowRect', [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        (user, 'GetWindowTextW', [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        (user, 'EnumWindows', [enum_callback, ctypes.c_ssize_t], wintypes.BOOL),
        (user, 'ClientToScreen', [wintypes.HWND, ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
        (user, 'IsWindow', [wintypes.HWND], wintypes.BOOL),
        (user, 'IsWindowVisible', [wintypes.HWND], wintypes.BOOL),
        (user, 'IsIconic', [wintypes.HWND], wintypes.BOOL),
        (user, 'IsChild', [wintypes.HWND, wintypes.HWND], wintypes.BOOL),
        (user, 'SetForegroundWindow', [wintypes.HWND], wintypes.BOOL),
        (user, 'GetAsyncKeyState', [ctypes.c_int], ctypes.c_short),
        (user, 'SetCapture', [wintypes.HWND], wintypes.HWND),
        (user, 'GetCapture', [], wintypes.HWND),
        (user, 'ReleaseCapture', [], wintypes.BOOL),
        (user, 'SetWindowPos', [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
        (user, 'SendMessageW', [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t),
        (user, 'PeekMessageW', [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT], wintypes.BOOL),
        (user, 'TranslateMessage', [ctypes.POINTER(wintypes.MSG)], wintypes.BOOL),
        (user, 'DispatchMessageW', [ctypes.POINTER(wintypes.MSG)], ctypes.c_ssize_t),
        (user, 'MsgWaitForMultipleObjectsEx', [wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD], wintypes.DWORD),
        (user, 'SetWindowRgn', [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL], ctypes.c_int),
        (user, 'SendInput', [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int], wintypes.UINT),
        (user, 'RegisterClassExW', [ctypes.POINTER(WindowClass)], wintypes.WORD),
        (user, 'UnregisterClassW', [wintypes.LPCWSTR, wintypes.HANDLE], wintypes.BOOL),
        (user, 'CreateWindowExW', [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HANDLE, wintypes.HANDLE, ctypes.c_void_p], wintypes.HWND),
        (user, 'DefWindowProcW', [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t),
        (user, 'DestroyWindow', [wintypes.HWND], wintypes.BOOL),
        (user, 'SetWindowLongPtrW', [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t),
        (user, 'GetClassLongPtrW', [wintypes.HWND, ctypes.c_int], ctypes.c_size_t),
        (user, 'SetClassLongPtrW', [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_size_t),
        (user, 'CallWindowProcW', [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t),
        (user, 'SetWindowsHookExW', [ctypes.c_int, hook_callback, wintypes.HANDLE, wintypes.DWORD], wintypes.HANDLE),
        (user, 'UnhookWindowsHookEx', [wintypes.HANDLE], wintypes.BOOL),
        (user, 'CallNextHookEx', [wintypes.HANDLE, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t], ctypes.c_ssize_t),
        (user, 'GetDC', [wintypes.HWND], wintypes.HDC),
        (user, 'ReleaseDC', [wintypes.HWND, wintypes.HDC], ctypes.c_int),
        (user, 'UpdateLayeredWindow', [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(Size),
            wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF, ctypes.POINTER(Blend), wintypes.DWORD], wintypes.BOOL),
        (gdi, 'CreateCompatibleDC', [wintypes.HDC], wintypes.HDC),
        (gdi, 'CreateRoundRectRgn', [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int], wintypes.HANDLE),
        (gdi, 'CreateRectRgn', [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int], wintypes.HANDLE),
        (gdi, 'CombineRgn', [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE, ctypes.c_int], ctypes.c_int),
        (gdi, 'CreateDIBSection', [wintypes.HDC, ctypes.POINTER(BitmapInfo), wintypes.UINT, ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD], wintypes.HANDLE),
        (gdi, 'SelectObject', [wintypes.HDC, wintypes.HANDLE], wintypes.HANDLE),
        (gdi, 'DeleteObject', [wintypes.HANDLE], wintypes.BOOL),
        (gdi, 'DeleteDC', [wintypes.HDC], wintypes.BOOL),
        (kernel, 'GetModuleHandleW', [wintypes.LPCWSTR], wintypes.HANDLE),
        (kernel, 'GetCurrentThreadId', [], wintypes.DWORD),
    )
    for library, name, arguments, result in specifications:
        function = getattr(library, name)
        function.argtypes = arguments
        function.restype = result
    _EXTERNAL_NATIVE = SimpleNamespace(user=user, kernel=kernel, gdi=gdi, callback=callback, hook_callback=hook_callback, enum_callback=enum_callback,
        WindowClass=WindowClass, WindowPosition=WindowPosition, Size=Size, BitmapInfo=BitmapInfo, Blend=Blend, Mouse=Mouse, Input=Input)
    return _EXTERNAL_NATIVE

def external_process_focused(pid):
    if sys.platform != 'win32' or not pid:
        return False
    user, kernel = windows_api()
    window = user.GetForegroundWindow()
    current = wintypes.DWORD()
    if window:
        user.GetWindowThreadProcessId(window, ctypes.byref(current))
    return current.value == pid

def set_capture_protection(window, enabled):
    if sys.platform != 'win32' or not window:
        return False
    try:
        user, kernel = windows_api()
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value != os.getpid():
            return False
        function = user.SetWindowDisplayAffinity
        function.argtypes, function.restype = [wintypes.HWND, wintypes.DWORD], wintypes.BOOL
        return bool(function(window, 0x11 if enabled else 0))
    except (OSError, AttributeError):
        return False

def protect_process_windows(enabled):
    if sys.platform != 'win32':
        return not enabled
    native = external_windows_api()
    results = []

    def visit(window, value):
        pid = wintypes.DWORD()
        native.user.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value == os.getpid() and native.user.IsWindowVisible(window):
            results.append(set_capture_protection(window, enabled))
        return True
    callback = native.enum_callback(visit)
    native.user.EnumWindows(callback, 0)
    return bool(results) and all(results)

def external_desktop_rect():
    user = external_windows_api().user
    user.GetSystemMetrics.argtypes, user.GetSystemMetrics.restype = [ctypes.c_int], ctypes.c_int
    width, height = user.GetSystemMetrics(0), user.GetSystemMetrics(1)
    if not 64 <= width <= 7680 or not 64 <= height <= 4320 or width * height > 16777216:
        raise ValueError('Unsupported display dimensions')
    return 0, 0, width, height

def external_game_window(previous=0):
    native = external_windows_api()
    found = []

    def inspect(window, value):
        if external_window_rect(window) and foreground_process(window)[1] == 'robloxplayerbeta.exe':
            found.append(window)
            return False
        return True
    if previous and native.user.IsWindow(previous) and not inspect(previous, 0):
        return previous
    native.user.EnumWindows(native.enum_callback(inspect), 0)
    return found[0] if found else 0

def external_window_rect(window):
    native = external_windows_api()
    rectangle, point = wintypes.RECT(), wintypes.POINT()
    if not window or not native.user.IsWindowVisible(window) or native.user.IsIconic(window):
        return None
    if not native.user.GetClientRect(window, ctypes.byref(rectangle)) or not native.user.ClientToScreen(window, ctypes.byref(point)):
        return None
    width, height = rectangle.right - rectangle.left, rectangle.bottom - rectangle.top
    return (point.x, point.y, width, height) if 64 <= width <= 7680 and 64 <= height <= 4320 and width * height <= 16777216 else None

def external_menu_rect(settings, size, position=None):
    width, height = (max(1, min(int(limit), int(value))) for limit, value in zip(size, settings['size']))
    position = settings['position'] if position is None else position
    x_pos, y_pos = (max(0, min(int(value), int(limit) - extent)) for value, limit, extent in zip(position, size, (width, height)))
    return x_pos, y_pos, width, height

def external_menu_interacting(dpg, controls):
    state = dpg.get_item_state('primary')
    return bool(state.get('active') or any(dpg.get_item_state(tag).get('active') for tag in controls.values()))

def external_menu_panel(dpg, size):
    dpg.set_primary_window('primary', False)
    dpg.configure_item('primary', label=VIEWPORT_TITLE, no_title_bar=False, no_resize=True,
        no_move=True, no_collapse=True, no_close=True, min_size=(64, 64), pos=(0, 0),
        width=int(size[0]), height=int(size[1]))

def external_fullscreen_panel(dpg, size):
    external_menu_panel(dpg, size)
    with dpg.theme() as transparent:
        with dpg.theme_component(dpg.mvWindowAppItem):
            dpg.add_theme_color(dpg.mvThemeCol_WindowBg, (0, 0, 0, 0))
            dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 0)
    dpg.bind_item_theme('primary', transparent)

def external_framebuffer_image(data, size, premultiplied=False):
    from PIL import Image
    width, height = map(int, size)
    if width < 1 or height < 1 or len(data) != width * height * 4:
        return None
    pixels = Image.frombytes('F', (width * 4, height), memoryview(data).cast('B'))
    pixels = pixels.point(lambda value: value * 255).convert('L')
    image = Image.frombytes('RGBa', (width, height), pixels.tobytes())
    return image if premultiplied else image.convert('RGBA')

class ExternalNativeInput:

    def __init__(self):
        self.native = external_windows_api()
        self.pid = 0

    def set_target(self, pid):
        self.pid = pid

    def key_down(self, key):
        return bool(self.native.user.GetAsyncKeyState(int(key)) & 0x8000)

    def move(self, x, y):
        if not external_process_focused(self.pid) or not -100 <= x <= 100 or not -100 <= y <= 100:
            return False
        event = self.native.Input()
        event.mouse = self.native.Mouse(int(x), int(y), 0, 1, 0, 0)
        return self.native.user.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) == 1

    def click(self):
        if not external_process_focused(self.pid) or self.key_down(1):
            return False
        events = (self.native.Input * 2)()
        events[0].mouse = self.native.Mouse(0, 0, 0, 2, 0, 0)
        events[1].mouse = self.native.Mouse(0, 0, 0, 4, 0, 0)
        count = self.native.user.SendInput(2, events, ctypes.sizeof(self.native.Input))
        if count == 1:
            self.native.user.SendInput(1, ctypes.byref(events[1]), ctypes.sizeof(self.native.Input))
        return count == 2

class ExternalMenuWindow:

    def __init__(self, handle=0):
        self.native = external_windows_api()
        self.handle = handle
        self.renderer = handle
        self.opacity = EXTERNAL_DEFAULTS['opacity']
        self.applied_opacity = None
        self.visible = False
        self.rectangle = None
        self.panel = None
        self.region = None
        self.drag = None
        self.drag_armed = False
        self.mouse_position = None
        self.title_height = 26
        self.input_at = 0.0
        self.redraw = True
        self.original = 0
        self.original_owner = None
        self.hook = 0
        user = self.native.user

        def guard(code, wparam, lparam):
            if code in (5, 9):
                target = wparam in (self.handle, self.renderer) or self.handle and user.IsChild(self.handle, wparam)
                if not self.handle:
                    title = ctypes.create_unicode_buffer(128)
                    target = user.GetWindowTextW(wparam, title, len(title)) and title.value == VIEWPORT_TITLE
                if target:
                    return 1
            return user.CallNextHookEx(self.hook, code, wparam, lparam)
        self.guard = self.native.hook_callback(guard)
        self.hook = user.SetWindowsHookExW(5, self.guard, None, self.native.kernel.GetCurrentThreadId())
        if not self.hook:
            raise OSError('Companion focus guard failed')
        if handle:
            try:
                self.attach(handle)
            except Exception:
                self.close()
                raise

    def attach(self, handle):
        if self.original:
            raise RuntimeError('Companion window already attached')
        self.handle = handle
        self.renderer = handle
        user = self.native.user

        def procedure(window, message, wparam, lparam):
            if message in (0xF, 0x5, 0x7E):
                self.redraw = True
            if message == 0x200 and (lparam, wparam) != self.mouse_position:
                self.mouse_position = lparam, wparam
                self.input_at = time.monotonic()
            if message in (0x201, 0x202, 0x204, 0x205, 0x207, 0x208, 0x20A, 0x20B, 0x20C, 0x20E):
                self.input_at = time.monotonic()
            if message == 0x21:
                return 3
            if message == 0x83:
                return 0
            if message == 0x86:
                return 1
            if message in (0x2A2, 0x2A3):
                self.mouse_position = None
                self.input_at = time.monotonic()
            if message == 0x201 and self.visible:
                if not self.drag_armed:
                    return 0
                point = wintypes.POINT()
                if self.panel:
                    x_pos = ctypes.c_short(lparam & 0xFFFF).value
                    y_pos = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    left, top, width, height = self.panel
                    if left <= x_pos < left + width and top <= y_pos < top + self.title_height:
                        if user.GetCursorPos(ctypes.byref(point)):
                            self.drag = point.x, point.y, left, top
                            user.SetCapture(self.handle)
                            return 0
            if message == 0x202:
                if self.drag:
                    return 0
                self.drag_armed = self.visible
            if message in (0x1F, 0x215):
                self.cancel_drag()
            if message == 0x46 and lparam:
                position = ctypes.cast(lparam, ctypes.POINTER(self.native.WindowPosition)).contents
                position.flags |= 0x10
                if not self.visible:
                    position.flags &= ~0x40
            return user.CallWindowProcW(self.original, window, message, wparam, lparam) if self.original else user.DefWindowProcW(window, message, wparam, lparam)
        self.procedure = self.native.callback(procedure)
        self.original = user.SetWindowLongPtrW(handle, -4, ctypes.cast(self.procedure, ctypes.c_void_p).value)
        if not self.original:
            raise OSError('Companion window setup failed')
        style = user.GetClassLongPtrW(handle, -26)
        if style & 0x60:
            user.SetClassLongPtrW(handle, -26, style & ~0x60)
        style = user.GetWindowLongW(handle, -16)
        user.SetWindowLongW(handle, -16, (style & ~0x21CF0000) | 0x80000000)
        style = user.GetWindowLongW(handle, -20)
        user.SetWindowLongW(handle, -20, (style | 0x08000000 | 0x80) & ~0x60321)
        user.SetWindowPos(handle, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x20 | 0x80)

    def set_owner(self, owner):
        self.original_owner = self.native.user.SetWindowLongPtrW(self.handle, -8, owner)

    def restore_focus(self, window):
        user = self.native.user
        if not window or user.GetForegroundWindow() or not user.IsWindow(window):
            return False
        return bool(user.SetForegroundWindow(window))

    def poll(self):
        if not self.native.user.GetAsyncKeyState(1) & 0x8000:
            self.drag_armed = self.visible

    def pump(self):
        message = wintypes.MSG()
        for unused in range(256):
            if not self.native.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                return True
            if message.message == 0x12:
                return False
            self.native.user.TranslateMessage(ctypes.byref(message))
            self.native.user.DispatchMessageW(ctypes.byref(message))
        return True

    def wait(self, delay, wake_on_input=False):
        deadline = time.monotonic() + delay
        input_at = self.input_at
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            result = self.native.user.MsgWaitForMultipleObjectsEx(0, None, max(1, math.ceil(remaining * 1000)), 0x4FF, 4)
            if result == 0xFFFFFFFF:
                raise OSError('Menu event wait failed')
            if not self.pump():
                return False
            if wake_on_input and self.input_at != input_at:
                return True

    def show(self, visible, pid=0, rectangle=None, panel=None):
        previous = self.visible
        self.visible = bool(visible)
        if self.visible:
            if self.applied_opacity != self.opacity:
                if self.opacity < 1 or self.applied_opacity is not None:
                    set_opacity(self.handle, self.opacity)
                self.applied_opacity = self.opacity
            if rectangle is not None:
                self.panel = tuple(panel) if panel is not None else (0, 0, *rectangle[2:])
                size = tuple(rectangle[2:])
                if size != self.region:
                    region = self.native.gdi.CreateRoundRectRgn(0, 0, size[0] + 1, size[1] + 1, 28, 28)
                    if not region or not self.native.user.SetWindowRgn(self.handle, region, True):
                        if region:
                            self.native.gdi.DeleteObject(region)
                        raise OSError('Menu boundary setup failed')
                    self.region = size
                if not previous or tuple(rectangle) != self.rectangle:
                    self.native.user.SetWindowPos(self.handle, wintypes.HWND(-1), *rectangle, 0x10 | 0x40)
                self.rectangle = tuple(rectangle)
            elif not previous:
                show_window(self.handle, True)
            if not previous:
                self.drag_armed = False
                self.input_at = time.monotonic()
                self.redraw = True
        else:
            self.cancel_drag()
            self.drag_armed = False
            if previous:
                show_window(self.handle, False)
        return self.visible

    def drag_position(self):
        if not self.drag:
            return None
        point = wintypes.POINT()
        self.native.user.GetCursorPos(ctypes.byref(point))
        position = self.drag[2] + point.x - self.drag[0], self.drag[3] + point.y - self.drag[1]
        if not self.native.user.GetAsyncKeyState(1) & 0x8000:
            self.cancel_drag()
        return position

    def cancel_drag(self):
        if self.drag:
            self.drag = None
            if self.native.user.GetCapture() == self.handle:
                self.native.user.ReleaseCapture()

    def close(self):
        self.cancel_drag()
        if self.original_owner is not None and self.native.user.IsWindow(self.renderer):
            self.native.user.SetWindowLongPtrW(self.renderer, -8, self.original_owner)
            self.original_owner = None
        if self.original and self.native.user.IsWindow(self.renderer):
            self.native.user.SetWindowLongPtrW(self.renderer, -4, self.original)
        self.original = 0
        if self.hook:
            self.native.user.UnhookWindowsHookEx(self.hook)
            self.hook = 0

OVERLAY_STRIP_ROWS = 64

class ExternalOverlay:

    def __init__(self, input_window=0):
        self.native = external_windows_api()
        native = self.native
        self.handle = 0
        self.screen = 0
        self.dc = 0
        self.bitmap = 0
        self.previous = 0
        self.bits = ctypes.c_void_p()
        self.size = (0, 0)
        self.visible = False
        self.module = native.kernel.GetModuleHandleW(None)
        self.class_name = 'SyntaxEsp-' + uuid.uuid4().hex

        def procedure(window, message, wparam, lparam):
            if message == 0x21:
                return 3
            if message == 0x14:
                return 1
            if input_window and (0x200 <= message <= 0x20E or message in (0x1F, 0x215)):
                return native.user.SendMessageW(input_window, message, wparam, lparam)
            return native.user.DefWindowProcW(window, message, wparam, lparam)
        self.procedure = native.callback(procedure)
        window_class = native.WindowClass()
        window_class.cbSize = ctypes.sizeof(window_class)
        window_class.lpfnWndProc = self.procedure
        window_class.hInstance = self.module
        window_class.lpszClassName = self.class_name
        self.registered = bool(native.user.RegisterClassExW(ctypes.byref(window_class)))
        if not self.registered:
            raise OSError('Overlay registration failed')
        try:
            self.handle = native.user.CreateWindowExW(0x80000 | (0 if input_window else 0x20) | 0x80 | 0x08000000,
                self.class_name, VIEWPORT_TITLE, 0x80000000, 0, 0, 1, 1, None, None, self.module, None)
            self.screen = native.user.GetDC(None)
            self.dc = native.gdi.CreateCompatibleDC(self.screen)
            if not self.handle or not self.screen or not self.dc:
                raise OSError('Overlay creation failed')
        except Exception:
            self.close()
            raise

    def show(self, visible):
        if bool(visible) != self.visible:
            show_window(self.handle, bool(visible))
            self.visible = bool(visible)

    def draw(self, image, rectangle, opacity=1.0, pid=0, after=None):
        native = self.native
        if pid and not external_process_focused(pid):
            self.show(False)
            return
        if not image.getbbox():
            self.show(False)
            native.user.SetWindowPos(self.handle, None, *rectangle, 0x10 | 0x4)
            return
        size = image.size
        if size != self.size:
            if self.bitmap:
                native.gdi.SelectObject(self.dc, self.previous)
                native.gdi.DeleteObject(self.bitmap)
                self.bitmap = 0
            info = native.BitmapInfo()
            info.header.biSize = ctypes.sizeof(info.header)
            info.header.biWidth, info.header.biHeight = size[0], -size[1]
            info.header.biPlanes, info.header.biBitCount = 1, 32
            self.bitmap = native.gdi.CreateDIBSection(self.screen, ctypes.byref(info), 0, ctypes.byref(self.bits), None, 0)
            if not self.bitmap or not self.bits.value:
                raise OSError('Overlay buffer failed')
            self.previous = native.gdi.SelectObject(self.dc, self.bitmap)
            self.size = size
        for top in range(0, size[1], OVERLAY_STRIP_ROWS):
            strip = image.crop((0, top, size[0], min(size[1], top + OVERLAY_STRIP_ROWS)))
            pixels = (strip if strip.mode == 'RGBa' else strip.convert('RGBa')).tobytes('raw', 'BGRa')
            ctypes.memmove(self.bits.value + top * size[0] * 4, pixels, len(pixels))
        destination = wintypes.POINT(rectangle[0], rectangle[1])
        source = wintypes.POINT(0, 0)
        dimensions = native.Size(*size)
        blend = native.Blend(0, 0, round(max(0, min(1, opacity)) * 255), 1)
        if pid and not external_process_focused(pid):
            self.show(False)
            return
        if not native.user.UpdateLayeredWindow(self.handle, self.screen, ctypes.byref(destination), ctypes.byref(dimensions), self.dc, ctypes.byref(source), 0, ctypes.byref(blend), 2):
            raise OSError('Overlay update failed')
        native.user.SetWindowPos(self.handle, wintypes.HWND(-1) if after is None else after, rectangle[0], rectangle[1], *size, 0x10 | 0x40)
        self.visible = True

    def close(self):
        native = self.native
        if self.bitmap:
            native.gdi.SelectObject(self.dc, self.previous)
            native.gdi.DeleteObject(self.bitmap)
            self.bitmap = 0
        if self.dc:
            native.gdi.DeleteDC(self.dc)
            self.dc = 0
        if self.screen:
            native.user.ReleaseDC(None, self.screen)
            self.screen = 0
        if self.handle:
            native.user.DestroyWindow(self.handle)
            self.handle = 0
        if self.registered:
            native.user.UnregisterClassW(self.class_name, self.module)
            self.registered = False

class ExternalBackdrop(ExternalOverlay):

    def __init__(self):
        super().__init__()
        self.frame_key = None
        self.clip_key = None

    def clip(self, rectangle, cutout):
        key = tuple(rectangle), tuple(cutout) if cutout is not None else None
        if key == self.clip_key:
            return
        if cutout is None:
            if self.clip_key is not None and not self.native.user.SetWindowRgn(self.handle, None, True):
                raise OSError('Background boundary reset failed')
            self.clip_key = key
            return
        left, top = cutout[0] - rectangle[0], cutout[1] - rectangle[1]
        region = self.native.gdi.CreateRectRgn(0, 0, rectangle[2], rectangle[3])
        hole = self.native.gdi.CreateRoundRectRgn(left, top, left + cutout[2] + 1, top + cutout[3] + 1, 28, 28)
        try:
            if not region or not hole or not self.native.gdi.CombineRgn(region, region, hole, 4):
                raise OSError('Background boundary setup failed')
            if not self.native.user.SetWindowRgn(self.handle, region, True):
                raise OSError('Background boundary setup failed')
            region = 0
            self.clip_key = key
        finally:
            if region:
                self.native.gdi.DeleteObject(region)
            if hole:
                self.native.gdi.DeleteObject(hole)

    def update(self, visible, rectangle, opacity, after=None, cutout=None):
        if not visible or opacity <= 0:
            changed = self.visible
            self.show(False)
            return changed
        self.clip(rectangle, cutout)
        key = tuple(rectangle), opacity
        if key != self.frame_key:
            from PIL import Image
            self.draw(Image.new('RGBA', rectangle[2:], (0, 0, 0, 255)), rectangle, opacity, after=after)
            self.frame_key = key
            return True
        elif not self.visible:
            self.native.user.SetWindowPos(self.handle, wintypes.HWND(-1) if after is None else after, *rectangle, 0x10 | 0x40)
            self.visible = True
            return True
        return False

EXTERNAL_LABEL_CACHE_FONTS = 4
EXTERNAL_LABEL_CACHE_MASKS = 512
EXTERNAL_LABEL_CACHE_BYTES = 2 * 1024 * 1024
_external_label_fonts = OrderedDict()
_external_label_font_lock = threading.RLock()

def external_label_font(font=None):
    from PIL import ImageFont
    if font is not None and not isinstance(font, ImageFont.FreeTypeFont):
        return font
    with _external_label_font_lock:
        key = id(font) if font is not None else None
        if key in _external_label_fonts:
            _external_label_fonts.move_to_end(key)
            return _external_label_fonts[key]
        source = font if font is not None else ImageFont.load_default()
        if not isinstance(source, ImageFont.FreeTypeFont):
            return source

        class LabelFont(ImageFont.FreeTypeFont):

            def __init__(self, source):
                self.source = source
                self.masks = OrderedDict()
                self.mask_bytes = 0
                self.mask_lock = threading.RLock()

            def __getattr__(self, name):
                return getattr(self.source, name)

            def getbbox(self, *args, **kwargs):
                return self.source.getbbox(*args, **kwargs)

            def getlength(self, *args, **kwargs):
                return self.source.getlength(*args, **kwargs)

            def getmask2(self, text, mode='', direction=None, features=None, language=None, stroke_width=0, anchor=None, ink=0, start=None, *args, **kwargs):
                def rasterize():
                    return self.source.getmask2(text, mode, direction, features, language, stroke_width, anchor, ink, start, *args, **kwargs)
                if mode == 'RGBA' or not isinstance(text, (str, bytes)) or len(text) > 256:
                    return rasterize()
                key = (text, mode, direction, tuple(features) if features is not None else None, language, stroke_width, anchor, ink,
                    tuple(start) if start is not None else None, args, tuple(sorted(kwargs.items())))
                try:
                    hash(key)
                except TypeError:
                    return rasterize()
                with self.mask_lock:
                    if key in self.masks:
                        self.masks.move_to_end(key)
                        return self.masks[key][0]
                    result = rasterize()
                    mask = result[0]
                    cost = mask.size[0] * mask.size[1]
                    if mask.mode in ('L', '1') and cost <= EXTERNAL_LABEL_CACHE_BYTES:
                        self.masks[key] = (result, cost)
                        self.mask_bytes += cost
                        while len(self.masks) > EXTERNAL_LABEL_CACHE_MASKS or self.mask_bytes > EXTERNAL_LABEL_CACHE_BYTES:
                            _, (_, removed) = self.masks.popitem(last=False)
                            self.mask_bytes -= removed
                    return result
        cached = LabelFont(source)
        _external_label_fonts[key] = cached
        while len(_external_label_fonts) > EXTERNAL_LABEL_CACHE_FONTS:
            _external_label_fonts.popitem(last=False)
        return cached

def render_external_overlay(snapshot, settings, size, cursor, font=None):
    from PIL import Image, ImageDraw
    image = Image.new('RGBA', tuple(size), (0, 0, 0, 0))
    if snapshot.get('state') != 'ready':
        return image
    draw = ImageDraw.Draw(image)
    label_font = None
    matrix = snapshot['matrix']
    esp, aim = settings['esp'], settings['aim']
    thickness = max(1, round(esp['thickness']))
    accent = tuple(esp['color'])
    palette = tuple(EXTERNAL_COLORS.values())

    def line(start, end, color, width=thickness, clipped=False):
        clipped = (start, end) if clipped else ExternalGeometry.clip_line(start, end, size)
        if clipped:
            draw.line(clipped, fill=(0, 0, 0, 210), width=width + 2)
            draw.line(clipped, fill=color, width=width)

    def label(position, text, color):
        nonlocal label_font
        if label_font is None:
            label_font = external_label_font(font if font is not None else draw.font)
        bounds = draw.textbbox((0, 0), text, font=label_font)
        draw.text((position[0] - (bounds[2] - bounds[0]) / 2, position[1]), text,
            font=label_font, fill=color, stroke_width=1, stroke_fill=(0, 0, 0, 235))
    if aim['enabled'] and aim['show_fov']:
        center = cursor if aim['center'] == 'cursor' else (size[0] / 2, size[1] / 2)
        radius = aim['fov']
        draw.ellipse((center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius), outline=(*EXTERNAL_COLORS[settings['theme']], 155), width=1)
    target = snapshot.get('target')
    entities = []
    if esp['enabled']:
        for entity in snapshot['entities']:
            if entity['health'] <= 0 or entity['ignored'] or entity['distance'] > esp['max_distance'] or esp['team_check'] and entity['same_team'] or esp['visible_only'] and not entity['visible']:
                continue
            color = (*palette[(entity['team'] // 8) % len(palette)], accent[3]) if esp['team_color'] and entity['team'] else accent
            if target and entity['id'] == target['id']:
                color = (230, 206, 128, 255)
            entities.append((entity, color))
            box_edges = ExternalGeometry.box_edges(matrix, entity['corners'], size)
            bounds = ExternalGeometry.box_bounds(box_edges)
            if not bounds:
                if esp['offscreen']:
                    clip = ExternalGeometry.clip_position(matrix, entity['position'])
                    if clip and abs(clip[0]) + abs(clip[1]) > 0.001:
                        angle = math.atan2(-clip[1], clip[0])
                        radius = max(20, min(size) * 0.42)
                        center = (size[0] / 2 + math.cos(angle) * radius, size[1] / 2 + math.sin(angle) * radius)
                        tip = (center[0] + 10 * math.cos(angle), center[1] + 10 * math.sin(angle))
                        left = (center[0] + 7 * math.cos(angle + 2.5), center[1] + 7 * math.sin(angle + 2.5))
                        right = (center[0] + 7 * math.cos(angle - 2.5), center[1] + 7 * math.sin(angle - 2.5))
                        draw.polygon((tip, left, right), fill=color, outline=(0, 0, 0, 240))
                continue
            left, top, right, bottom = bounds
            if esp['fill']:
                draw.rectangle(bounds, fill=(*color[:3], esp['fill_alpha']))
            if esp['boxes'] == '3d':
                for edge in box_edges:
                    line(*edge, color, clipped=True)
            elif esp['boxes'] == '2d':
                for start, end in (((left, top), (right, top)), ((left, top), (left, bottom)), ((right, top), (right, bottom)), ((left, bottom), (right, bottom))):
                    line(start, end, color)
            elif esp['boxes'] == 'corner':
                horizontal, vertical = (right - left) * 0.25, (bottom - top) * 0.2
                for x, dx in ((left, horizontal), (right, -horizontal)):
                    for y, dy in ((top, vertical), (bottom, -vertical)):
                        line((x, y), (x + dx, y), color)
                        line((x, y), (x, y + dy), color)
            if esp['skeleton']:
                clips = {name: ExternalGeometry.clip_position(matrix, part['position']) for name, part in entity['parts'].items()}
                for first, second in EXTERNAL_SKELETON:
                    if first in clips and second in clips:
                        edge = ExternalGeometry.clip_edge(clips[first], clips[second], size)
                        if edge:
                            line(*edge, color, 1, clipped=True)
            if esp['health']:
                fraction = max(0, min(1, entity['health'] / entity['max_health']))
                draw.rectangle((left - 7, top - 1, left - 3, bottom + 1), fill=(10, 10, 12, 220))
                draw.rectangle((left - 6, bottom - (bottom - top) * fraction, left - 4, bottom), fill=(round(225 * (1 - fraction)), round(180 * fraction + 45), 90, 255))
            if esp['names']:
                label(((left + right) / 2, max(0, top - 19)), entity['display'], color)
            if esp['distance']:
                label(((left + right) / 2, bottom + 2), f"{entity['distance']:.0f} studs", (222, 223, 232, 235))
            if esp['tools'] and entity['tools']:
                label(((left + right) / 2, bottom + 19), ' / '.join(entity['tools'][:2]), color)
            if esp['tracers']:
                line((size[0] / 2, size[1] - 2), ((left + right) / 2, bottom), (*color[:3], 170), 1)
    if esp['enabled'] and esp['radar'] and min(size) >= 220:
        center = (104, size[1] - 104)
        draw.rounded_rectangle((14, size[1] - 194, 194, size[1] - 14), radius=12, fill=(23, 22, 29, 195), outline=(*accent[:3], 220), width=1)
        line((center[0] - 75, center[1]), (center[0] + 75, center[1]), (120, 118, 136, 130), 1)
        line((center[0], center[1] - 75), (center[0], center[1] + 75), (120, 118, 136, 130), 1)
        local = snapshot.get('local')
        origin = local['position'] if local else snapshot['camera_position']
        for entity, color in entities:
            direction = ExternalGeometry.transform(snapshot['camera_rotation'], ExternalGeometry.subtract(entity['position'], origin), True)
            point = (direction[0] * 75 / esp['radar_range'], direction[2] * 75 / esp['radar_range'])
            length = math.hypot(*point)
            if length > 75:
                point = tuple(component * 75 / length for component in point)
            x, y = center[0] + point[0], center[1] + point[1]
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=color)
        draw.polygon(((center[0], center[1] - 6), (center[0] - 4, center[1] + 4), (center[0] + 4, center[1] + 4)), fill=(230, 230, 238, 255))
    if target:
        point = target['point']
        draw.ellipse((point[0] - 3, point[1] - 3, point[0] + 3, point[1] + 3), fill=(230, 206, 128, 255))
    return image

def render_external_surface(snapshot, settings, size, cursor, menu_open, font=None):
    from PIL import Image
    image = render_external_overlay(snapshot, settings, size, cursor, font)
    if settings['opacity'] != 1:
        image.putalpha(image.getchannel('A').point([round(value * settings['opacity']) for value in range(256)]))
    alpha = round(settings['background_opacity'] * 255) if menu_open else 0
    if alpha:
        background = Image.new('RGBA', tuple(size), (0, 0, 0, alpha))
        background.alpha_composite(image)
        return background
    return image

def render_external_desktop(snapshot, settings, desktop, game, cursor, menu_open, font=None):
    from PIL import Image
    image = Image.new('RGBA', desktop[2:], (0, 0, 0, round(settings['background_opacity'] * 255))) if menu_open else None
    if game and snapshot.get('state') == 'ready':
        layer = render_external_surface(snapshot, settings, game[2:], cursor, False, font)
        if image is None:
            return layer, game
        image.alpha_composite(layer, (game[0] - desktop[0], game[1] - desktop[1]))
    return image, desktop

EXTERNAL_KEY_NAMES = {1: 'Left mouse', 2: 'Right mouse', 4: 'Middle mouse', 5: 'Mouse 4',
    6: 'Mouse 5', 16: 'Shift', 17: 'Control', 18: 'Alt', 32: 'Space', 45: 'Insert'}

def external_key_name(key):
    if key in EXTERNAL_KEY_NAMES:
        return EXTERNAL_KEY_NAMES[key]
    if 48 <= key <= 90:
        return chr(key)
    if 112 <= key <= 135:
        return 'F' + str(key - 111)
    return 'VK ' + str(key)

def external_status_message(snapshot):
    if snapshot.get('write_error'):
        return 'Could not access Roblox memory'
    message = snapshot.get('message')
    if snapshot.get('state') in ('loading', 'error', 'offsets', 'mismatch') and isinstance(message, str) and message.strip():
        return message
    messages = {'waiting': 'Waiting for Roblox', 'paused': 'Switch back to Roblox',
        'loading': 'Waiting for Roblox data', 'mismatch': 'Roblox version unavailable',
        'offsets': 'Resolving Roblox offsets',
        'error': 'Could not connect to Roblox', 'ready': 'Roblox connected'}
    return messages.get(snapshot.get('state'), 'Waiting for Roblox')

class ExternalInterface:

    def __init__(self, dpg, store, engine, resources, config, *, standalone=False, embedded=False, lua_builder=None):
        self.dpg = dpg
        self.store = store
        self.engine = engine
        self.resources = Path(resources)
        self.config = copy.deepcopy(config)
        self.pending_values = {}
        self.pending_at = 0.0
        self.controls = {}
        self.themes = {}
        self.textures = {}
        self.capture = None
        self.menu_open = False
        self.menu_key_down = True
        self.selected_entity = None
        self.player_signature = None
        self.player_values = {}
        self.explorer_signature = None
        self.explorer_selected = 0
        self.property_signature = None
        self.header_signature = None
        self.live_signature = None
        self.ack_ready = None
        self.ack_remaining = None
        self.snapshot = {}
        self._themes()
        dpg.configure_app(manual_callback_management=True)
        with dpg.texture_registry(show=False, tag='external_textures'):
            pass
        self._fonts()
        with dpg.window(tag='primary', label=VIEWPORT_TITLE, no_title_bar=False, no_saved_settings=True, no_close=True):
            with dpg.group(horizontal=True):
                dpg.add_text('Waiting for Roblox', tag='external_state', color=(198, 176, 139, 255))
                if not embedded:
                    dpg.add_button(label='Hide', callback=lambda: setattr(self, 'menu_open', False))
                    dpg.add_button(label='Close', tag='external_close', show=standalone, callback=dpg.stop_dearpygui)
            dpg.add_text(external_key_name(config['menu_key']) + ' toggles menu', tag='menu_hint', color=(161, 156, 173, 255))
            dpg.add_text('', tag='external_summary', color=(161, 156, 173, 255))
            dpg.add_separator()
            with dpg.tab_bar(tag='external_tabs'):
                with dpg.tab(label='Visuals', tag='external_visuals'):
                    self.option('esp.enabled', 'Enable ESP')
                    with dpg.collapsing_header(label='Player visuals', default_open=True):
                        self.option('esp.boxes', 'Boxes')
                        for field, label in (('skeleton', 'Skeletons'), ('names', 'Player names'), ('health', 'Health bars'),
                            ('distance', 'Distance'), ('tools', 'Equipped tools'), ('tracers', 'Tracers'), ('fill', 'Translucent fill'), ('offscreen', 'Offscreen arrows')):
                            self.option('esp.' + field, label)
                        self.option('esp.thickness', 'Line thickness')
                        self.option('esp.fill_alpha', 'Fill opacity')
                        self.option('esp.color', 'ESP color')
                    with dpg.collapsing_header(label='Filters and radar', default_open=True):
                        for field, label in (('team_check', 'Hide teammates'), ('team_color', 'Team colors'), ('visible_only', 'Visible players only'), ('npcs', 'Include NPCs'), ('radar', 'Radar')):
                            self.option('esp.' + field, label)
                        self.option('esp.max_distance', 'Maximum distance')
                        self.option('esp.radar_range', 'Radar range')
                with dpg.tab(label='Combat', tag='external_combat'):
                    with dpg.tab_bar():
                        with dpg.tab(label='Aim'):
                            self.option('aim.enabled', 'Enable aimbot')
                            self.option('aim.mode', 'Method')
                            self.binding('aim.key', 'Activation')
                            self.option('aim.key_mode', 'Key mode')
                            self.option('aim.part', 'Target part')
                            self.option('aim.priority', 'Priority')
                            self.option('aim.center', 'FOV center')
                            self.option('aim.fov', 'FOV radius')
                            self.option('aim.show_fov', 'Draw FOV')
                            self.option('aim.smooth_x', 'Horizontal smoothing')
                            self.option('aim.smooth_y', 'Vertical smoothing')
                            self.option('aim.sensitivity', 'Mouse sensitivity')
                            self.option('aim.sticky', 'Keep the same target')
                            with dpg.collapsing_header(label='Target checks', default_open=True):
                                self.option('aim.team_check', 'Skip teammates')
                                self.option('aim.wall_check', 'Skip hidden players')
                                self.option('aim.forcefield_check', 'Skip protected players')
                                self.option('aim.min_health', 'Minimum health')
                                self.option('aim.max_distance', 'Maximum distance')
                            with dpg.collapsing_header(label='Prediction'):
                                self.option('aim.prediction', 'Velocity prediction')
                                self.option('aim.lead_x', 'Horizontal lead (seconds)')
                                self.option('aim.lead_y', 'Vertical lead (seconds)')
                                self.option('aim.projectile_speed', 'Projectile speed')
                                self.option('aim.drop', 'Projectile gravity')
                        with dpg.tab(label='Trigger'):
                            self.option('trigger.enabled', 'Enable triggerbot')
                            self.binding('trigger.key', 'Activation')
                            self.option('trigger.key_mode', 'Key mode')
                            self.option('trigger.delay', 'Delay before firing (seconds)')
                            self.option('trigger.interval', 'Time between shots (seconds)')
                            self.option('trigger.head_only', 'Head only')
                            self.option('trigger.team_check', 'Skip teammates')
                            self.option('trigger.wall_check', 'Skip hidden players')
                            self.option('trigger.forcefield_check', 'Skip protected players')
                            self.option('trigger.max_distance', 'Maximum distance')
                            dpg.add_text('Use your activation key', color=(161, 156, 173, 255))
                with dpg.tab(label='World', tag='external_world'):
                    dpg.add_text('Changes affect your client only', color=(161, 156, 173, 255))
                    with dpg.collapsing_header(label='Movement', default_open=True):
                        for field, label in (('speed_enabled', 'Custom walk speed'), ('speed', 'Walk speed'), ('jump_enabled', 'Custom jump'),
                            ('jump', 'Jump power/height'), ('noclip', 'Noclip'), ('fly', 'Fly with WASD'), ('fly_speed', 'Fly speed')):
                            self.option('world.' + field, label)
                        dpg.add_text('Space: up / Ctrl: down', color=(161, 156, 173, 255))
                    with dpg.collapsing_header(label='Camera and environment', default_open=True):
                        for field, label in (('fov_enabled', 'Custom camera FOV'), ('fov', 'Camera FOV'), ('gravity_enabled', 'Custom gravity'),
                            ('gravity', 'Gravity'), ('fullbright', 'Fullbright'), ('fog_disabled', 'Remove fog'), ('time_enabled', 'Custom time of day'), ('time', 'Time of day')):
                            self.option('world.' + field, label)
                    with dpg.collapsing_header(label='Hitboxes'):
                        self.option('world.hitbox', 'Larger enemy hitboxes')
                        self.option('world.hitbox_size', 'Hitbox size')
                    dpg.add_button(label='Reset world settings', callback=self.restore_world)
                with dpg.tab(label='Players', tag='external_players'):
                    with dpg.group(horizontal=True):
                        dpg.add_button(label='Refresh', callback=lambda: engine.command('refresh'))
                        dpg.add_button(label='Reset ignored players', callback=lambda: self.save('ignored', []))
                    with dpg.child_window(tag='player_rows', height=260, border=True):
                        pass
                    dpg.add_text('Select a player', tag='player_details', wrap=520)
                    with dpg.group(horizontal=True):
                        dpg.add_button(label='Copy username', callback=lambda: self.copy_player('name'))
                        dpg.add_button(label='Copy user ID', callback=lambda: self.copy_player('user_id'))
                        dpg.add_button(label='Ignore player', tag='player_ignore', callback=self.ignore_player)
                    with dpg.group(horizontal=True):
                        dpg.add_button(label='Spectate', tag='player_spectate', enabled=False, callback=lambda: engine.command('spectate'))
                        dpg.add_button(label='Go to player', tag='player_teleport', enabled=False, callback=lambda: engine.command('teleport'))
                        dpg.add_button(label='Stop spectating', callback=lambda: engine.command('restore'))
                if lua_builder is not None:
                    with dpg.tab(label='Lua VM', tag='external_lua'):
                        lua_builder()
                with dpg.tab(label='Explorer', tag='external_explorer'):
                    with dpg.group(horizontal=True):
                        dpg.add_button(label='DataModel', callback=lambda: engine.command('explore', address=0))
                        dpg.add_button(label='Collapse all', callback=lambda: engine.command('explore', address=0, expanded=False))
                        dpg.add_button(label='Refresh', callback=lambda: engine.command('refresh'))
                    dpg.add_text('Waiting for DataModel', tag='explorer_path', wrap=580)
                    with dpg.child_window(tag='explorer_rows', height=300, border=True, no_scrollbar=False, horizontal_scrollbar=True):
                        pass
                    dpg.add_text('', tag='explorer_message', color=(198, 176, 139, 255), wrap=580)
                    dpg.add_text('Select an object', tag='property_title')
                    with dpg.child_window(tag='property_rows', height=220, border=True):
                        pass
                    dpg.add_text('Drag values with the mouse', color=(161, 156, 173, 255))
                with dpg.tab(label='Settings', tag='external_settings'):
                    self.option('theme', 'Theme')
                    self.option('opacity', 'Window opacity')
                    self.option('background_opacity', 'Background opacity')
                    self.option('fps', 'Overlay FPS')
                    self.binding('menu_key', 'Menu shortcut')
                    dpg.add_text('Offsets update automatically', color=(161, 156, 173, 255))
                    dpg.add_text('Your settings save automatically', color=(161, 156, 173, 255))
        if not embedded:
            external_menu_panel(dpg, config['size'])
        dpg.bind_theme(self.themes[config['theme']])

    def request_ack(self):
        dpg = self.dpg
        self.ack_ready = time.monotonic() + 10
        dpg.configure_item('primary', show=False)
        with dpg.window(tag='external_ack', label='Enable External?', pos=(14, 14),
            width=max(300, self.config['size'][0] - 28), no_close=True, no_resize=True,
            no_move=True, no_collapse=True, no_saved_settings=True):
            dpg.add_text(' '.join(('Do you acknowledge that', 'external features can be detected',
                'and that Syntax bears no', 'responsibility if account is banned.')), wrap=280)
            dpg.add_text('Yes unlocks in 10 seconds.', tag='external_ack_countdown')
            with dpg.group(horizontal=True):
                dpg.add_button(label='Yes', tag='external_ack_yes', enabled=False, callback=self.accept_ack)
                dpg.add_button(label='Cancel', callback=dpg.stop_dearpygui)

    def accept_ack(self, *arguments):
        if self.ack_ready is None or time.monotonic() < self.ack_ready:
            return
        self.config = self.store.update(enabled=True, acknowledged=True)
        self.engine.configure(self.config)
        self.ack_ready = None
        self.dpg.delete_item('external_ack')
        self.dpg.configure_item('primary', show=True)

    def update_ack(self, now):
        if self.ack_ready is None:
            return False
        remaining = max(0, math.ceil(self.ack_ready - now))
        if remaining == self.ack_remaining:
            return False
        self.ack_remaining = remaining
        self.dpg.set_value('external_ack_countdown', f'Yes unlocks in {remaining} seconds.' if remaining else 'You can continue now.')
        self.dpg.configure_item('external_ack_yes', enabled=remaining == 0)
        return True

    def _themes(self):
        dpg = self.dpg
        for name, accent in EXTERNAL_COLORS.items():
            with dpg.theme() as theme:
                with dpg.theme_component(dpg.mvAll):
                    for field, color in ((dpg.mvThemeCol_WindowBg, (22, 21, 27, 255)), (dpg.mvThemeCol_ChildBg, (29, 27, 35, 255)),
                        (dpg.mvThemeCol_TitleBg, (29, 27, 35, 255)), (dpg.mvThemeCol_TitleBgActive, (54, 46, 65, 255)),
                        (dpg.mvThemeCol_TitleBgCollapsed, (29, 27, 35, 255)),
                        (dpg.mvThemeCol_FrameBg, (37, 34, 44, 255)), (dpg.mvThemeCol_Button, (48, 43, 57, 255)),
                        (dpg.mvThemeCol_FrameBgHovered, (*tuple(round(channel * 0.4) for channel in accent), 255)),
                        (dpg.mvThemeCol_FrameBgActive, (*tuple(round(channel * 0.5) for channel in accent), 255)),
                        (dpg.mvThemeCol_ButtonHovered, (*tuple(round(channel * 0.65) for channel in accent), 255)),
                        (dpg.mvThemeCol_ButtonActive, (*tuple(round(channel * 0.75) for channel in accent), 255)),
                        (dpg.mvThemeCol_Header, (54, 46, 65, 255)), (dpg.mvThemeCol_HeaderHovered, (*tuple(round(channel * 0.6) for channel in accent), 255)),
                        (dpg.mvThemeCol_HeaderActive, (*tuple(round(channel * 0.7) for channel in accent), 255)),
                        (dpg.mvThemeCol_Tab, (36, 32, 43, 255)), (dpg.mvThemeCol_TabActive, (*tuple(round(channel * 0.5) for channel in accent), 255)),
                        (dpg.mvThemeCol_TabHovered, (*tuple(round(channel * 0.65) for channel in accent), 255)),
                        (dpg.mvThemeCol_ScrollbarBg, (22, 21, 27, 255)), (dpg.mvThemeCol_ScrollbarGrab, (58, 52, 67, 255)),
                        (dpg.mvThemeCol_ScrollbarGrabHovered, (*tuple(round(channel * 0.5) for channel in accent), 255)),
                        (dpg.mvThemeCol_ScrollbarGrabActive, (*tuple(round(channel * 0.65) for channel in accent), 255)),
                        (dpg.mvThemeCol_ResizeGrip, (*accent, 55)), (dpg.mvThemeCol_ResizeGripHovered, (*accent, 140)),
                        (dpg.mvThemeCol_ResizeGripActive, rgba(accent)), (dpg.mvThemeCol_TextSelectedBg, (*accent, 85)),
                        (dpg.mvThemeCol_CheckMark, rgba(accent)), (dpg.mvThemeCol_SliderGrab, rgba(accent)),
                        (dpg.mvThemeCol_SliderGrabActive, rgba(accent)), (dpg.mvThemeCol_Separator, (58, 52, 67, 255)),
                        (dpg.mvThemeCol_SeparatorHovered, (*accent, 160)), (dpg.mvThemeCol_SeparatorActive, rgba(accent)),
                        (dpg.mvThemeCol_Border, (58, 52, 67, 255)), (dpg.mvThemeCol_Text, (224, 219, 232, 255))):
                        dpg.add_theme_color(field, color)
                    for field, value in ((dpg.mvStyleVar_WindowRounding, 14), (dpg.mvStyleVar_FrameRounding, 8),
                        (dpg.mvStyleVar_ChildRounding, 10), (dpg.mvStyleVar_TabRounding, 8), (dpg.mvStyleVar_GrabRounding, 6)):
                        dpg.add_theme_style(field, value)
                    dpg.add_theme_style(dpg.mvStyleVar_WindowPadding, 14, 12)
                    dpg.add_theme_style(dpg.mvStyleVar_FramePadding, 8, 5)
                    dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 8)
            self.themes[name] = theme

    def _fonts(self):
        directory = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
        candidates = [directory / name for name in ('segoeui.ttf', 'arial.ttf')]
        candidates.extend(Path(name) for name in ('/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', '/usr/share/fonts/TTF/DejaVuSans.ttf',
            '/usr/share/fonts/noto/NotoSans-Regular.ttf', '/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf'))
        path = next((path for path in candidates if path.is_file()), None)
        if path:
            with self.dpg.font_registry():
                font = self.dpg.add_font(str(path), 16)
            self.dpg.bind_font(font)

    def value(self, field):
        group, separator, name = field.partition('.')
        return self.config[group][name] if separator else self.config[group]

    def display_value(self, field):
        value = self.value(field)
        return EXTERNAL_CHOICE_LABELS[field].get(value, value) if field in EXTERNAL_CHOICE_LABELS else value

    def save(self, field, value):
        self.flush(force=True)
        group, separator, name = field.partition('.')
        self.config = self.store.update(**{group: {name: value} if separator else value})
        self.engine.configure(self.config)
        if field == 'theme':
            self.dpg.bind_theme(self.themes[self.config['theme']])
        self.dpg.set_value('menu_hint', external_key_name(self.config['menu_key']) + ' toggles menu')

    def change(self, field, value):
        group, separator, name = field.partition('.')
        if not self.pending_values:
            self.pending_at = time.monotonic()
        if separator:
            self.pending_values.setdefault(group, {})[name] = value
            self.config[group][name] = value
        else:
            self.pending_values[group] = value
            self.config[group] = value
        self.config = ExternalSettings._validated(self.config)
        self.engine.configure(self.config)
        if field == 'theme':
            self.dpg.bind_theme(self.themes[self.config['theme']])

    def flush(self, force=False):
        if not self.pending_values or not force and time.monotonic() - self.pending_at < 0.25:
            return
        self.config = self.store.update(**self.pending_values)
        self.pending_values.clear()
        self.engine.configure(self.config)

    def option(self, field, label):
        dpg = self.dpg
        value = self.value(field)
        arguments = {'label': label, 'tag': 'option_' + field, 'user_data': field,
            'default_value': value, 'callback': lambda sender, value, field: self.change(field, value)}
        if type(value) is bool:
            tag = dpg.add_checkbox(**arguments)
        elif field in EXTERNAL_CHOICES:
            labels = EXTERNAL_CHOICE_LABELS.get(field, {})
            reverse = {label: value for value, label in labels.items()}
            arguments['default_value'] = self.display_value(field)
            arguments['callback'] = lambda sender, value, field: self.change(field, reverse.get(value, value))
            tag = dpg.add_combo([labels.get(value, value) for value in EXTERNAL_CHOICES[field]], width=260, **arguments)
        elif field == 'esp.color':
            tag = dpg.add_color_edit(width=260, no_inputs=True, alpha_bar=True, display_type=dpg.mvColorEdit_uint8, **arguments)
        else:
            low, high = EXTERNAL_RANGES[field]
            tag = (dpg.add_slider_int if type(value) is int else dpg.add_slider_float)(width=260, min_value=low,
                max_value=high, no_input=True, clamped=True, **arguments)
        self.controls[field] = tag

    def binding(self, field, label):
        tag = 'binding_' + field
        self.dpg.add_button(label=label + ': ' + external_key_name(self.value(field)), tag=tag,
            user_data=(field, label), callback=self.capture_key, width=260)
        self.controls[field] = tag

    def capture_key(self, sender, value, data):
        field, label = data
        self.capture = {'field': field, 'label': label, 'started': time.monotonic(), 'released': False}
        self.dpg.configure_item(sender, label='Press a key (Esc cancels)')

    def poll_menu(self, controller):
        pressed = controller.key_down(self.config['menu_key'])
        changed = pressed and not self.menu_key_down and not self.capture
        self.menu_key_down = pressed
        if changed:
            self.menu_open = not self.menu_open
        return bool(changed)

    def poll_keys(self, controller):
        if not self.capture:
            return
        capture = self.capture
        if not capture['released']:
            capture['released'] = not controller.key_down(1)
            return
        key = next((key for key in range(1, 256) if controller.key_down(key)), 0)
        if key or time.monotonic() - capture['started'] > 8:
            if key and key != 27:
                self.save(capture['field'], key)
            self.dpg.configure_item(self.controls[capture['field']], label=capture['label'] + ': ' + external_key_name(self.value(capture['field'])))
            self.capture = None
            return True

    def restore_world(self, *arguments):
        self.flush(force=True)
        world = {field: False for field, value in self.config['world'].items() if type(value) is bool and field != 'writes'}
        self.config = self.store.update(world=world)
        self.engine.configure(self.config)
        self.engine.command('restore')
        self.sync(self.config)

    def copy_player(self, field):
        if self.selected_entity:
            self.dpg.set_clipboard_text(str(self.selected_entity[field]))

    def ignore_player(self, *arguments):
        if not self.selected_entity or not self.selected_entity['user_id']:
            return
        user_id = self.selected_entity['user_id']
        ignored = set(self.config['ignored'])
        ignored.remove(user_id) if user_id in ignored else ignored.add(user_id)
        self.save('ignored', sorted(ignored))

    def icon(self, kind):
        if not NAME_RE.fullmatch(kind):
            return 0
        if kind in self.textures:
            return self.textures[kind]
        path = self.resources / 'external-assets' / 'icons' / (kind + '.png')
        if not path.is_file():
            self.textures[kind] = 0
            return 0
        from PIL import Image
        with Image.open(path) as source:
            image = source.convert('RGBA')
            image.thumbnail((20, 20))
            pixels = array.array('f', (component / 255 for pixel in image.getdata() for component in pixel))
        texture = self.dpg.add_static_texture(image.width, image.height, pixels, parent='external_textures')
        self.textures[kind] = texture
        return texture

    def sync(self, config):
        config = copy.deepcopy(config)
        for key, value in self.pending_values.items():
            if isinstance(value, dict):
                config[key].update(value)
            else:
                config[key] = value
        config = ExternalSettings._validated(config)
        previous = self.config
        self.config = config
        dpg = self.dpg
        if previous['theme'] != config['theme']:
            dpg.bind_theme(self.themes[config['theme']])
        for field, tag in self.controls.items():
            if field.endswith('.key') or field == 'menu_key':
                continue
            if not dpg.is_item_active(tag):
                dpg.set_value(tag, self.display_value(field))
        dpg.set_value('menu_hint', external_key_name(config['menu_key']) + ' toggles menu')
        for tag in ('player_spectate', 'player_teleport'):
            dpg.configure_item(tag, enabled=bool(config['world']['writes'] and self.snapshot.get('writes') and self.selected_entity))

    def update(self, snapshot):
        self.snapshot = snapshot
        dpg = self.dpg
        ready = snapshot.get('state') == 'ready'
        count = len(snapshot.get('entities', ()))
        header = external_status_message(snapshot), ready, bool(snapshot.get('write_error')), count
        first = self.header_signature is None
        changed = header != self.header_signature
        if changed:
            self.header_signature = header
            dpg.set_value('external_state', header[0])
            dpg.configure_item('external_state', color=(160, 190, 166, 255) if ready and not header[2] else (198, 176, 139, 255))
            dpg.set_value('external_summary', f'Players: {count}')
        tab = dpg.get_value('external_tabs')
        players = tab == dpg.get_alias_id('external_players')
        explorer = tab == dpg.get_alias_id('external_explorer')
        signature = (tab, snapshot.get('selected'), snapshot.get('writes'), self.config['world']['writes'])
        if players:
            signature += (tuple((entity['id'], entity['display'], entity['team_name'], round(entity['health']),
                round(entity['distance']), entity.get('ignored'), entity.get('user_id'), entity.get('max_health')) for entity in snapshot.get('entities', ())),)
        elif explorer:
            signature += (snapshot.get('explorer'),)
        if first or signature != self.live_signature:
            self.live_signature = signature
            if first or players:
                self._players(snapshot)
                changed = True
            if first or explorer:
                self._explorer(snapshot)
                changed = True
        return changed

    def _players(self, snapshot):
        dpg = self.dpg
        entities = snapshot.get('entities', ())
        selected = snapshot.get('selected', 0)
        self.selected_entity = next((entity for entity in entities if entity['id'] == selected), None)
        signature = tuple(entity['id'] for entity in entities)
        values = {entity['id']: (entity['display'], entity['team_name'], round(entity['health']),
            round(entity['distance']), entity['id'] == selected) for entity in entities}
        if signature != self.player_signature:
            self.player_signature = signature
            dpg.delete_item('player_rows', children_only=True)
            with dpg.table(parent='player_rows', tag='players_table', width=-1, header_row=True,
                row_background=True, borders_innerH=True, policy=dpg.mvTable_SizingStretchProp):
                for name, weight in (('Player', 3.0), ('Team', 1.2), ('Health', 1.0), ('Distance', 1.3)):
                    dpg.add_table_column(label=name, tag='player_column_' + name.lower(),
                        width_stretch=True, init_width_or_weight=weight)
                for entity in entities:
                    prefix = 'player_value_' + str(entity['id'])
                    with dpg.table_row():
                        dpg.add_selectable(label=entity['display'], default_value=entity['id'] == selected,
                            tag=prefix + '_selected',
                            user_data=entity['id'], callback=lambda sender, value, user_data: self.engine.command('select', id=user_data))
                        for field, value in zip(('team', 'health', 'distance'), values[entity['id']][1:4]):
                            dpg.add_text(str(value), tag=prefix + '_' + field)
        else:
            for address, row in values.items():
                previous = self.player_values[address]
                prefix = 'player_value_' + str(address)
                if row[0] != previous[0]:
                    dpg.configure_item(prefix + '_selected', label=row[0])
                for field, value, old in zip(('team', 'health', 'distance', 'selected'), row[1:], previous[1:]):
                    if value != old:
                        dpg.set_value(prefix + '_' + field, value if field == 'selected' else str(value))
        self.player_values = values
        entity = self.selected_entity
        details = '\n'.join((entity['display'], '@' + entity['name'], f"Health: {entity['health']:.0f}/{entity['max_health']:.0f}", f"User ID: {entity['user_id']}")) if entity else 'Select a player'
        dpg.set_value('player_details', details)
        dpg.configure_item('player_ignore', enabled=bool(entity and entity['user_id']), label='Unignore player' if entity and entity['ignored'] else 'Ignore player')
        for tag in ('player_spectate', 'player_teleport'):
            dpg.configure_item(tag, enabled=bool(entity and snapshot.get('state') == 'ready' and snapshot.get('writes') and self.config['world']['writes']))

    def _explorer(self, snapshot):
        dpg = self.dpg
        explorer = snapshot.get('explorer') or empty_external_explorer()
        items = explorer.get('items', ())
        selected = explorer.get('selected', 0)
        root = explorer.get('root', explorer.get('address'))
        signature = (root, tuple((item['address'], item.get('depth', 0), item.get('name'), item.get('class'),
            item.get('expanded', False), item.get('count', 1), item.get('load_more', False), item.get('remaining', 0), item.get('placeholder', False)) for item in items))
        dpg.set_value('explorer_path', explorer.get('path') or explorer.get('name', 'Waiting for DataModel'))
        dpg.set_value('explorer_message', explorer.get('message', ''))
        if signature != self.explorer_signature:
            scroll = dpg.get_y_scroll('explorer_rows') if self.explorer_signature and self.explorer_signature[0] == root else 0
            self.explorer_signature = signature
            dpg.delete_item('explorer_rows', children_only=True)
            for item in items:
                address = item['address']
                with dpg.group(horizontal=True, parent='explorer_rows', indent=item.get('depth', 0) * 18, horizontal_spacing=5):
                    if item.get('load_more'):
                        dpg.add_button(label='Load more (' + str(item['remaining']) + ')',
                            tag='explorer_more_' + str(address), user_data=address,
                            callback=lambda sender, value, address: self.engine.command('explore', address=address, more=True))
                        continue
                    expanded = item.get('expanded', False)
                    dpg.add_button(label='v' if expanded and item.get('count', 1) else '>' if item.get('count', 1) else '',
                        tag='explorer_expand_' + str(address), width=24, enabled=bool(item.get('count', 1)), user_data=(address, not expanded),
                        callback=lambda sender, value, data: self.engine.command('explore', address=data[0], expanded=data[1]))
                    texture = self.icon(item['class'])
                    if texture:
                        dpg.add_image(texture, width=18, height=18)
                    dpg.add_selectable(label=item['name'], tag='explorer_select_' + str(address),
                        default_value=not item.get('placeholder') and address == selected, enabled=not item.get('placeholder', False),
                        user_data=address, callback=lambda sender, value, address: self.engine.command('inspect', address=address))
                    with dpg.tooltip('explorer_select_' + str(address)):
                        dpg.add_text(item['class'])
            dpg.set_y_scroll('explorer_rows', scroll)
        for address in (self.explorer_selected, selected):
            tag = 'explorer_select_' + str(address)
            if address and dpg.does_item_exist(tag):
                dpg.set_value(tag, address == selected)
        self.explorer_selected = selected
        properties = explorer.get('properties', ())
        editable = bool(self.config['world']['writes'] and snapshot.get('writes') and snapshot.get('state') == 'ready')
        signature = (selected, tuple((item['field'], item.get('readonly', False)) for item in properties))
        if signature != self.property_signature:
            self.property_signature = signature
            dpg.delete_item('property_rows', children_only=True)
            dpg.set_value('property_title', 'Properties' if selected else 'Select an object')
            for item in properties:
                field, value = item['field'], item['value']
                tag = 'property_' + field
                if item.get('readonly'):
                    dpg.add_text(field + ': ' + str(value), tag=tag, parent='property_rows')
                    continue
                low, high = item['minimum'], item['maximum']
                if field == 'Camera.FieldOfView':
                    low, high = 20, 120
                elif field == 'Lighting.ClockTime':
                    low, high = 0, 24
                arguments = {'label': field.split('.')[-1], 'default_value': value,
                    'tag': tag, 'parent': 'property_rows', 'width': 260, 'speed': 0.1,
                    'min_value': low, 'max_value': high, 'no_input': True, 'clamped': True,
                    'enabled': editable, 'user_data': (selected, field),
                    'callback': lambda sender, value, data: self.engine.command('property', address=data[0], field=data[1], value=value[:3] if isinstance(value, (list, tuple)) else value)}
                if isinstance(value, list):
                    dpg.add_drag_floatx(size=3, **arguments)
                else:
                    dpg.add_drag_float(**arguments)
        else:
            for item in properties:
                tag = 'property_' + item['field']
                if item.get('readonly'):
                    dpg.set_value(tag, item['field'] + ': ' + str(item['value']))
                elif not dpg.is_item_active(tag):
                    dpg.set_value(tag, item['value'])
                    dpg.configure_item(tag, enabled=editable)

def run_external_standalone(directory=None):
    return main(initial_page='external', directory=directory)

def run_external(directory, parent_pid=0, stop_path=None, *, standalone=False, show_event=None):
    if sys.platform != 'win32':
        return 1
    store = ExternalSettings(directory)
    stop = Path(stop_path) if stop_path else store.path.parent / ('standalone.stop' if standalone else 'session.stop')
    config = store.read()
    if not config['acknowledged'] or not standalone and not config['enabled']:
        return 0
    store.path.parent.mkdir(parents=True, exist_ok=True)
    session = os.environ.get('SYNTAX_EXTERNAL_SESSION', '')
    session = session if re.fullmatch('[a-f0-9]{32}', session) else ''
    runtime = engine = overlay = None
    logger = logging.getLogger('syntax.external.' + str(os.getpid()))
    handler = RotatingFileHandler(store.path.parent / 'companion.log', maxBytes=262144, backupCount=2, encoding='utf-8')
    logger.addHandler(handler)
    try:
        runtime = ExternalRuntime(directory, parent_pid, session, standalone, show_event)
        if not runtime.primary:
            return 0
        session = runtime.session
        show_event = runtime.show
        channel = ExternalUiChannel(directory, session)
        if standalone:
            stop.unlink(missing_ok=True)
        config = store.read()
        native = external_windows_api()
        try:
            awareness = native.user.SetProcessDpiAwarenessContext
            awareness.argtypes, awareness.restype = [wintypes.HANDLE], wintypes.BOOL
            if not awareness(wintypes.HANDLE(-4)):
                native.user.SetProcessDPIAware()
        except (OSError, AttributeError):
            try:
                native.user.SetProcessDPIAware()
            except (OSError, AttributeError):
                pass
        controller = ExternalNativeInput()
        engine = ExternalEngine(directory, config, controller=controller, session=session)
        from PIL import ImageFont
        fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
        font_path = next((fonts / name for name in ('segoeui.ttf', 'arial.ttf') if (fonts / name).is_file()), None)
        font = ImageFont.truetype(str(font_path), 14) if font_path else ImageFont.load_default()
        if not config['enabled'] or not config['acknowledged']:
            return 0
        engine.start()
        checked = rendered = -math.inf
        foreground_checked = 0
        process_checked_at = -math.inf
        process_name = ''
        pid = 0
        game_window = game_pid = 0
        game_checked = -math.inf
        drawn_snapshot = None
        drawn_cursor = None
        drawn_rectangle = None
        while not engine.stop.is_set():
            message = wintypes.MSG()
            for unused in range(256):
                if not native.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    break
                if message.message == 0x12:
                    return 0
                native.user.TranslateMessage(ctypes.byref(message))
                native.user.DispatchMessageW(ctypes.byref(message))
            now = time.monotonic()
            runtime.update(now)
            if now - checked >= 0.2:
                checked = now
                current = store.read()
                stopped = stop.exists() and not (runtime.standalone and parent_pid)
                parent_closed = not runtime.standalone and not parent_alive(int(parent_pid))
                if stopped or parent_closed:
                    with external_preferences_lock(store.path.parent / 'launch.lock'):
                        runtime.update(now, force=True)
                        stopped = stop.exists() and not (runtime.standalone and parent_pid)
                        parent_closed = not runtime.standalone and not parent_alive(int(parent_pid))
                        if stopped or parent_closed:
                            runtime.closing = True
                            runtime.publish(now)
                if stopped or not current['enabled'] or not current['acknowledged'] or parent_closed or engine.stop.is_set():
                    break
                if current != config:
                    engine.configure(current)
                    if overlay and current['stream_proof'] != config['stream_proof']:
                        set_capture_protection(overlay.handle, current['stream_proof'])
                    config = current
                    drawn_snapshot = None
            foreground = native.user.GetForegroundWindow()
            foreground_pid = wintypes.DWORD()
            if foreground:
                native.user.GetWindowThreadProcessId(foreground, ctypes.byref(foreground_pid))
            if (foreground != foreground_checked or foreground_pid.value != pid
                    or foreground and not process_name and now - process_checked_at >= 1):
                process_checked_at = now
                foreground_checked, process_name = foreground_process()
                current_pid = wintypes.DWORD()
                if foreground_checked:
                    native.user.GetWindowThreadProcessId(foreground_checked, ctypes.byref(current_pid))
                pid = current_pid.value
            roblox = bool(process_name == 'robloxplayerbeta.exe' and foreground == foreground_checked and pid)
            if roblox:
                game_window, game_pid = foreground, pid
            elif now - game_checked >= 1:
                game_checked = now
                game_window = external_game_window(game_window)
                game_process = wintypes.DWORD()
                if game_window:
                    native.user.GetWindowThreadProcessId(game_window, ctypes.byref(game_process))
                game_pid = game_process.value
            game_rectangle = external_window_rect(game_window) if game_window else None
            focused = bool(roblox and game_window == foreground and game_rectangle)
            if show_event is not None and show_event.is_set():
                show_event.clear()
            inspecting = channel.inspecting()
            for action, values in channel.commands():
                if action != 'menu':
                    engine.command(action, **values)
            point = wintypes.POINT()
            native.user.GetCursorPos(ctypes.byref(point))
            cursor = (point.x - game_rectangle[0], point.y - game_rectangle[1]) if game_rectangle else (0, 0)
            engine.focus(focused=focused, inspect=bool(game_rectangle and inspecting), editing=bool(game_rectangle and inspecting),
                pid=game_pid if game_rectangle else 0, size=game_rectangle[2:] if game_rectangle else (1, 1),
                cursor=cursor, blocked=bool(inspecting or not focused))
            controller.set_target(pid if focused else 0)
            snapshot = engine.snapshot()
            channel.publish_state(snapshot, False, now)
            fresh = focused and snapshot.get('state') == 'ready' and snapshot.get('pid') == pid and now - snapshot.get('created', 0) < 0.5
            if fresh and now - rendered >= 1 / min(config['fps'], 30):
                if snapshot is not drawn_snapshot or cursor != drawn_cursor or game_rectangle != drawn_rectangle:
                    image = render_external_surface(snapshot, config, game_rectangle[2:], cursor, False, font)
                    if overlay is None:
                        overlay = ExternalOverlay()
                        set_capture_protection(overlay.handle, config['stream_proof'])
                    overlay.draw(image, game_rectangle, pid=pid)
                    drawn_snapshot, drawn_cursor, drawn_rectangle = snapshot, cursor, game_rectangle
                rendered = now
            elif not fresh:
                if overlay:
                    overlay.show(False)
                drawn_snapshot = None
                drawn_rectangle = None
            delay = max(0, 1 / (30 if fresh else 20 if game_window or inspecting else 12) - (time.monotonic() - now))
            if delay:
                result = native.user.MsgWaitForMultipleObjectsEx(0, None, max(1, math.ceil(delay * 1000)), 0x4FF, 4)
                if result == 0xFFFFFFFF:
                    raise OSError('Overlay event wait failed')
        return 0
    except Exception as error:
        logger.exception('External companion failed')
        try:
            atomic_json(store.path.parent / 'status.json', {'pid': os.getpid(), 'session': session, 'created': time.time(),
                'state': 'error', 'message': error_message(error), 'players': 0, 'version': ''})
        except OSError:
            pass
        return 1
    finally:
        try:
            if runtime and runtime.primary:
                with external_preferences_lock(store.path.parent / 'launch.lock'):
                    runtime.closing = True
                    runtime.publish()
        except OSError:
            logger.exception('External ownership cleanup failed')
        for resource, method in ((engine, 'shutdown'), (overlay, 'close'), (runtime, 'close')):
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception:
                    logger.exception('External cleanup failed')
        logger.removeHandler(handler)
        handler.close()
_fault_stream = None

CUSTOM_LOGO_COLORS = {'custom_red': '#ef4444', 'custom_orange': '#f97316', 'custom_gold': '#eab308', 'custom_lime': '#84cc16', 'custom_green': '#22c55e', 'custom_teal': '#14b8a6', 'custom_cyan': '#06b6d4', 'custom_blue': '#3b82f6', 'custom_violet': '#8b5cf6', 'custom_pink': '#ec4899'}
LOGO_COLORS = {**THEME_COLORS, **CUSTOM_LOGO_COLORS}

def theme_image(theme, resources, custom=None):
    from PIL import Image, ImageColor, ImageOps
    color = normalize_color(custom) if theme == 'custom' else LOGO_COLORS.get(theme, THEME_COLORS['purple'])
    with Image.open(Path(resources) / 'syntax.ico') as original:
        image = original.convert('RGBA')
    shadow = tuple(channel // 8 for channel in ImageColor.getrgb(color))
    result = ImageOps.colorize(ImageOps.grayscale(image), shadow, 'white', mid=color, midpoint=140)
    result.putalpha(image.getchannel('A'))
    return result

def image_data_uri(image):
    from io import BytesIO
    with BytesIO() as buffer:
        image.save(buffer, format='PNG', optimize=True)
        return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')

def theme_logos(resources):
    prefix = 'data:image/png;base64,'
    try:
        logos = config_json(read_limited(Path(resources) / 'configs' / 'logos.json', 1048576))
        if not isinstance(logos, dict) or set(logos) != set(LOGO_COLORS):
            raise ValueError('Invalid theme logos')
        for value in logos.values():
            if not isinstance(value, str) or not value.startswith(prefix) or len(value) > 131072:
                raise ValueError('Invalid theme logo')
            content = base64.b64decode(value[len(prefix):], validate=True)
            if len(content) < 45 or content[:16] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' or struct.unpack('>II', content[16:24]) != (96, 96) or content[-12:] != b'\x00\x00\x00\x00IEND\xaeB`\x82':
                raise ValueError('Invalid theme image')
        return logos
    except (OSError, ValueError, TypeError):
        pass
    import io
    from PIL import Image
    logos = {}
    for theme in LOGO_COLORS:
        image = theme_image(theme, resources)
        image.thumbnail((96, 96), Image.Resampling.LANCZOS)
        with io.BytesIO() as buffer:
            image.save(buffer, format='PNG', optimize=True)
            logos[theme] = 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')
    return logos

class SingleInstance:

    def __init__(self, directory):
        self.primary = True
        self.mutex = None
        self.event = None
        self.thread = None
        self.stop_event = threading.Event()
        if sys.platform != 'win32':
            return
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateMutexW.restype = wintypes.HANDLE
        self.kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        self.kernel.CreateEventW.restype = wintypes.HANDLE
        self.kernel.SetEvent.argtypes = [wintypes.HANDLE]
        self.kernel.SetEvent.restype = wintypes.BOOL
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        identifier = hashlib.sha256(str(Path(directory).resolve()).lower().encode()).hexdigest()[:20]
        name = 'Local\\Syntax-' + identifier
        ctypes.set_last_error(0)
        self.mutex = self.kernel.CreateMutexW(None, False, name)
        if not self.mutex:
            raise OSError(ctypes.get_last_error(), 'Cannot create application mutex')
        self.primary = ctypes.get_last_error() != 183
        self.event = self.kernel.CreateEventW(None, False, False, name + '-show')
        if not self.event:
            self.close()
            raise OSError('Cannot create application event')
        if not self.primary:
            self.kernel.SetEvent(self.event)

    def listen(self, restore):
        if not self.event or not self.primary or self.thread is not None:
            return

        def worker():
            while not self.stop_event.is_set():
                if self.kernel.WaitForSingleObject(self.event, 500) == 0 and (not self.stop_event.is_set()):
                    try:
                        restore()
                    except Exception:
                        logging.getLogger('syntax').exception('Window restore failed')
        self.thread = threading.Thread(target=worker, name='syntax-instance', daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.event:
            self.kernel.SetEvent(self.event)
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
        for name in ('event', 'mutex'):
            handle = getattr(self, name)
            if handle:
                self.kernel.CloseHandle(handle)
                setattr(self, name, None)

def configure_logging(directory):
    global _fault_stream
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger('syntax')
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(directory / 'syntax.log', maxBytes=1024 * 1024, backupCount=3, encoding='utf-8')
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(threadName)s %(message)s'))
        logger.addHandler(handler)
    if _fault_stream is None:
        path = directory / 'native-crash.log'
        if path.exists() and path.stat().st_size > 1024 * 1024:
            path.replace(directory / 'native-crash.previous.log')
        _fault_stream = path.open('a', encoding='utf-8')
        faulthandler.enable(_fault_stream, all_threads=True)

    def thread_error(arguments):
        logger.error('Background worker failed', exc_info=(arguments.exc_type, arguments.exc_value, arguments.exc_traceback))

    def main_error(kind, value, traceback):
        logger.critical('Application failed', exc_info=(kind, value, traceback))
    threading.excepthook = thread_error
    sys.excepthook = main_error
    return logger

def startup_command(script):
    if getattr(sys, 'frozen', False):
        arguments = [str(Path(sys.executable).resolve()), '--background']
    else:
        executable = Path(sys.executable).resolve()
        if executable.name.lower() == 'python.exe' and executable.with_name('pythonw.exe').exists():
            executable = executable.with_name('pythonw.exe')
        arguments = [str(executable), str(Path(script).resolve()), '--background']
    return subprocess.list2cmdline(arguments)

def set_startup(enabled, script):
    if sys.platform != 'win32':
        if enabled:
            raise RuntimeError('Windows startup required')
        return
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, 'Software\\Microsoft\\Windows\\CurrentVersion\\Run', 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, 'Syntax', 0, winreg.REG_SZ, startup_command(script))
        else:
            try:
                winreg.DeleteValue(key, 'Syntax')
            except FileNotFoundError:
                pass

class DesktopIntegration:

    def __init__(self, app, resources):
        self.app = app
        self.resources = Path(resources)
        self.icon = None
        self.ready = threading.Event()
        self.error = ''
        self.exiting = False
        self._lock = threading.Lock()
        self.stream_proof = False

    def start(self):
        if sys.platform != 'win32':
            return
        with self._lock:
            if self.icon is not None or self.exiting:
                return
            self.ready.clear()
            self.error = ''
            try:
                import pystray
                picture = theme_image(self.app.settings.get('theme'), self.resources, self.app.settings.get('custom_color'))
                self.icon = pystray.Icon('Syntax', picture, 'Syntax', menu=pystray.Menu(pystray.MenuItem('Open Syntax', self.restore, default=True), pystray.MenuItem('Exit', self.exit)))
                self.icon.run_detached(setup=self._setup)
            except Exception as error:
                self.error = str(error)
                self.icon = None
                self.app.log(f'[!] Tray unavailable: {error}')

    def _setup(self, icon):
        if self.exiting or self.icon is not icon:
            icon.stop()
            return
        icon.visible = True
        self.ready.set()

    def _cancel_start(self, icon):
        with self._lock:
            if self.icon is not icon:
                return
            self.icon = None
            self.ready.clear()
        if icon is not None:
            icon.stop()

    def set_theme(self, theme):
        with self._lock:
            if self.icon is None or self.exiting:
                return
            try:
                color = self.app.settings.get('custom_color') if theme == 'custom' and getattr(self.app, 'settings', None) else None
                self.icon.icon = theme_image(theme, self.resources, color)
            except Exception as error:
                self.app.log(f'[!] Tray theme failed: {error}')

    def hide(self):
        self.start()
        if self.icon is None or not self.ready.wait(2) or self.exiting:
            return False
        if self.app.window:
            self.app.set_window_activity(False)
            self.app.window.hide()
        return True

    def restore(self, *arguments):
        if self.app.window and (not self.exiting):
            self.app.window.show()
            self.app.window.restore()
            self.app.set_window_activity(True)
            if self.stream_proof:
                protect_process_windows(True)

    def set_stream_proof(self, enabled):
        if not protect_process_windows(enabled) and enabled:
            protect_process_windows(self.stream_proof)
            raise RuntimeError('Capture protection unavailable')
        self.stream_proof = bool(enabled)

    def exit(self, *arguments):
        self.exiting = True
        if self.app.window:
            self.app.window.destroy()

    def closing(self):
        if not self.exiting and self.app.settings.get('tray'):
            self.start()
            if self.icon is not None and self.ready.is_set():
                threading.Thread(target=self.hide, name='syntax-hide', daemon=True).start()
                return False
        return True

    def stop(self):
        self.exiting = True
        self.ready.clear()
        icon, self.icon = (self.icon, None)
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                logging.getLogger('syntax').exception('Tray shutdown failed')

def native_window_handle(native):
    handle = native.Handle
    try:
        return int(handle)
    except (TypeError, ValueError, OverflowError):
        return int(handle.ToInt64())

def set_browser_memory(window, active):
    native = getattr(window, 'native', None)
    if sys.platform != 'win32' or native is None:
        return

    def apply():
        try:
            from Microsoft.Web.WebView2.Core import CoreWebView2MemoryUsageTargetLevel as Level
            core = None if native.IsDisposed else native.webview.CoreWebView2
            if core is not None:
                core.MemoryUsageTargetLevel = Level.Normal if active else Level.Low
        except Exception as error:
            logging.getLogger('syntax').info('Browser memory: %s', error)
    try:
        from System import Action
        native.BeginInvoke(Action(apply))
    except Exception as error:
        logging.getLogger('syntax').info('Browser memory: %s', error)

def trim_process_memory():
    import gc
    gc.collect()
    if sys.platform != 'win32':
        return
    trim = ctypes.WinDLL('kernel32').SetProcessWorkingSetSize
    trim.argtypes = [wintypes.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
    trim.restype = wintypes.BOOL
    unlimited = ctypes.c_size_t(-1).value
    trim(wintypes.HANDLE(-1), unlimited, unlimited)

def round_window(window):
    if sys.platform != 'win32' or window.native is None:
        return
    from System import Action
    from System.Drawing import Region
    from System.Drawing.Drawing2D import GraphicsPath

    def apply():
        native = window.native
        if native.IsDisposed or native.Width < 24 or native.Height < 24:
            return
        diameter = round((24 if window.min_size == (380, 240) else 16) * native.DeviceDpi / 96)
        path = GraphicsPath()
        try:
            path.AddArc(0, 0, diameter, diameter, 180, 90)
            path.AddArc(native.Width - diameter, 0, diameter, diameter, 270, 90)
            path.AddArc(native.Width - diameter, native.Height - diameter, diameter, diameter, 0, 90)
            path.AddArc(0, native.Height - diameter, diameter, diameter, 90, 90)
            path.CloseFigure()
            previous = native.Region
            native.Region = Region(path)
            if previous is not None:
                previous.Dispose()
        finally:
            path.Dispose()
    if window.native.InvokeRequired:
        window.native.Invoke(Action(apply))
    else:
        apply()

def set_window_layout(window, main=False):
    window.min_size = (980, 640) if main else (380, 210)
    if sys.platform != 'win32':
        if main:
            import webview
            screen = webview.screens[0]
            width, height = min(1240, screen.width), min(800, screen.height)
            window.resize(width, height)
            window.move(screen.x + (screen.width - width) // 2, screen.y + (screen.height - height) // 2)
        return
    from System import Action
    from System.Drawing import Point, Size
    from System.Windows.Forms import Screen

    def apply():
        native = window.native
        if native.IsDisposed:
            raise RuntimeError('Window is closed')
        area = Screen.FromControl(native).WorkingArea
        scale = native.DeviceDpi / 96
        width = min(round((1240 if main else 380) * scale), area.Width)
        height = min(round((800 if main else 210) * scale), area.Height)
        native.MaximumSize = Size(0, 0)
        native.MinimumSize = Size(min(round(window.min_size[0] * scale), width), min(round(window.min_size[1] * scale), height))
        native.Size = Size(width, height)
        native.Location = Point(area.X + (area.Width - width) // 2, area.Y + (area.Height - height) // 2)
        native.MaximizeBox = main
        if not main:
            native.MaximumSize = native.Size
        round_window(window)
    window.native.Invoke(Action(apply))

VERSION = '2.1.0'
EXECUTABLE_NAME = 'Syntax.exe'
UPDATE_ARCHIVE_NAME = EXECUTABLE_NAME + '.zip'
MAX_UPDATE_BYTES = 128 * 1024 * 1024
GITHUB_OWNER = 'Astraliscute'
GITHUB_REPO = 'Syntax'
OFFSET_STORE = None
HEADERS = {'Accept': 'application/vnd.github+json', 'User-Agent': 'Syntax/' + VERSION, 'X-GitHub-Api-Version': '2022-11-28'}

def repository(owner, repo):
    owner, repo = (str(owner).strip(), str(repo).strip())
    if not re.fullmatch('[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})', owner):
        raise ValueError('Invalid GitHub owner')
    if not re.fullmatch('[A-Za-z0-9_.-]{1,100}', repo) or repo in ('.', '..'):
        raise ValueError('Invalid repository name')
    return (owner, repo)

def version_key(tag):
    match = re.fullmatch(r'(?i)(?:release[-_ ]*|v)?(\d+)\.(\d+)(?:\.(\d+))?(?:[-+]([0-9A-Za-z.-]+))?', str(tag).strip())
    if not match:
        raise ValueError('Invalid version tag')
    return tuple((int(part or 0) for part in match.groups()[:3]))

def release_version(tag):
    major, minor, patch = version_key(tag)
    return f'{major}.{minor}' + (f'.{patch}' if patch else '')

def check_release(owner, repo, get=None):
    result = {'state': 'unconfigured', 'current': VERSION, 'latest': '', 'url': '', 'asset': '', 'download': '', 'size': 0, 'sha256': '', 'error': ''}
    if not owner or not repo:
        return result
    response = None
    try:
        owner, repo = repository(owner, repo)
        response = (get or requests.get)(f'https://api.github.com/repos/{owner}/{repo}/releases/latest', headers=HEADERS, timeout=(4, 8))
        if response.status_code == 404:
            return {**result, 'state': 'no_release', 'error': 'Release not found'}
        if response.status_code in (403, 429):
            return {**result, 'state': 'error', 'error': 'Request limit reached'}
        response.raise_for_status()
        release = response.json()
        if not isinstance(release, dict):
            raise ValueError('Invalid release response')
        tag = str(release.get('tag_name', ''))
        if len(tag) > 100:
            raise ValueError('Invalid version tag')
        result['latest'] = release_version(tag)
        newer = version_key(tag) > version_key(VERSION)
        if release.get('draft') or release.get('prerelease'):
            raise ValueError('Stable release unavailable')
        url = str(release.get('html_url', ''))
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.netloc != 'github.com' or not parsed.path.lower().startswith(f'/{owner}/{repo}/releases/tag/'.lower()):
            raise ValueError('Invalid release URL')
        result['url'] = url
        assets = release.get('assets')
        if not isinstance(assets, list) or len(assets) > 1000:
            raise ValueError('Invalid release assets')
        matches = [asset for asset in assets if isinstance(asset, dict) and asset.get('name') == UPDATE_ARCHIVE_NAME]
        if not matches:
            return {**result, 'state': 'missing_asset', 'error': 'Syntax.exe.zip missing'}
        if len(matches) != 1:
            raise ValueError('Duplicate update assets')
        asset = matches[0]
        download_url = asset.get('browser_download_url', '')
        from urllib.parse import unquote
        target = urlparse(download_url)
        parts = target.path.split('/')
        prefix = f'/{owner}/{repo}/releases/download/'.lower()
        if (target.scheme != 'https' or target.netloc != 'github.com' or target.query or target.fragment
                or not target.path.lower().startswith(prefix) or len(parts) != 7
                or unquote(parts[-2]) != tag or parts[-1] != UPDATE_ARCHIVE_NAME):
            raise ValueError('Invalid download URL')
        size = asset.get('size')
        if asset.get('state') != 'uploaded' or type(size) is not int or not 22 <= size <= MAX_UPDATE_BYTES:
            raise ValueError('Invalid update asset')
        digest = asset.get('digest')
        if digest is not None and not re.fullmatch(r'sha256:[a-fA-F0-9]{64}', str(digest)):
            raise ValueError('Invalid update digest')
        result.update(state='available' if newer else 'current', asset=UPDATE_ARCHIVE_NAME, download=download_url,
                      size=size, sha256=digest.split(':', 1)[1].lower() if digest else '')
        return result
    except (ValueError, TypeError, KeyError, requests.RequestException) as error:
        message = str(error) if isinstance(error, ValueError) else 'Update check failed'
        return {**result, 'state': 'error', 'error': message}
    finally:
        if response is not None and callable(getattr(response, 'close', None)):
            response.close()

def executable_digest(path, size=0, digest=''):
    path = Path(path)
    actual = path.stat().st_size
    if not 256 <= actual <= MAX_UPDATE_BYTES or size and actual != size:
        raise ValueError('Invalid executable size')
    with path.open('rb') as stream:
        header = stream.read(64)
        if header[:2] != b'MZ':
            raise ValueError('Invalid executable header')
        offset = struct.unpack_from('<I', header, 60)[0]
        if not 64 <= offset <= min(actual - 26, 1024 * 1024):
            raise ValueError('Invalid executable offset')
        stream.seek(offset)
        pe = stream.read(26)
        if pe[:4] != b'PE\0\0' or struct.unpack_from('<H', pe, 4)[0] != 0x8664 or struct.unpack_from('<H', pe, 24)[0] != 0x20B:
            raise ValueError('Unsupported executable architecture')
        stream.seek(0)
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    result = value.hexdigest()
    if digest and result != digest.lower():
        raise ValueError('Update checksum mismatch')
    return result

def download_update(release, path, cancel, progress=None, get=None):
    progress = progress or (lambda received, total: None)
    deadline = time.monotonic() + 180
    received = 0
    checksum = hashlib.sha256()
    path = Path(path)
    created = False
    try:
        if cancel.is_set():
            raise RuntimeError('Update cancelled')
        with (get or requests.get)(release['download'], stream=True, timeout=(5, 15)) as response:
            response.raise_for_status()
            final = urlparse(getattr(response, 'url', release['download']))
            if final.scheme != 'https' or not (final.hostname == 'github.com' or (final.hostname or '').endswith('.githubusercontent.com')):
                raise ValueError('Invalid download redirect')
            with path.open('xb') as stream:
                created = True
                for chunk in response.iter_content(65536):
                    if cancel.is_set():
                        raise RuntimeError('Update cancelled')
                    if time.monotonic() > deadline:
                        raise TimeoutError('Update download timed out')
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > release['size'] or received > MAX_UPDATE_BYTES:
                        raise ValueError('Update download too large')
                    stream.write(chunk)
                    checksum.update(chunk)
                    progress(received, release['size'])
                stream.flush()
                os.fsync(stream.fileno())
        if cancel.is_set():
            raise RuntimeError('Update cancelled')
        if received != release['size'] or not 22 <= received <= MAX_UPDATE_BYTES:
            raise ValueError('Invalid archive size')
        digest = checksum.hexdigest()
        if release['sha256'] and digest != release['sha256']:
            raise ValueError('Update checksum mismatch')
        return digest
    except Exception:
        if created:
            path.unlink(missing_ok=True)
        raise

def extract_update_archive(path, destination, cancel):
    destination = Path(destination)
    created = False
    deadline = time.monotonic() + 60
    try:
        if cancel.is_set():
            raise RuntimeError('Update cancelled')
        if not 22 <= Path(path).stat().st_size <= MAX_UPDATE_BYTES:
            raise ValueError('Invalid archive size')
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) != 1 or entries[0].filename != EXECUTABLE_NAME:
                raise ValueError('Invalid update archive')
            entry = entries[0]
            mode = entry.external_attr >> 16 & 0o170000
            if entry.is_dir() or entry.flag_bits & 1 or mode not in (0, 0o100000):
                raise ValueError('Invalid archive entry')
            if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError('Unsupported archive compression')
            if not 256 <= entry.file_size <= MAX_UPDATE_BYTES:
                raise ValueError('Invalid executable size')
            received = 0
            with archive.open(entry) as source, destination.open('xb') as output:
                created = True
                while True:
                    if cancel.is_set():
                        raise RuntimeError('Update cancelled')
                    if time.monotonic() > deadline:
                        raise TimeoutError('Update extraction timed out')
                    chunk = source.read(65536)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > entry.file_size or received > MAX_UPDATE_BYTES:
                        raise ValueError('Update extraction too large')
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            if received != entry.file_size:
                raise ValueError('Incomplete update archive')
        if cancel.is_set():
            raise RuntimeError('Update cancelled')
        return executable_digest(destination, received)
    except Exception:
        if created:
            destination.unlink(missing_ok=True)
        raise

def prepare_update(release, target, directory, cancel, progress=None, get=None):
    target = Path(target).resolve()
    if target.name.lower() != EXECUTABLE_NAME.lower() or not target.is_file():
        raise ValueError('Run installed Syntax.exe')
    previous = executable_digest(target)
    updates = Path(directory) / 'updates'
    token = uuid.uuid4().hex
    workspace = updates / token
    workspace.mkdir(parents=True)
    source = workspace / EXECUTABLE_NAME
    archive = target.with_name(UPDATE_ARCHIVE_NAME + '.bak')
    downloaded = False
    pending = None
    try:
        download_update(release, archive, cancel, progress, get)
        downloaded = True
        digest = extract_update_archive(archive, source, cancel)
        size = source.stat().st_size
        with tempfile.NamedTemporaryFile(prefix='Syntax-update-', suffix='.exe', dir=target.parent, delete=False) as stream:
            pending = Path(stream.name)
        shutil.copy2(source, pending)
        executable_digest(pending, size, digest)
        data = {'schema': 1, 'pid': os.getpid(), 'token': token, 'version': release['latest'], 'current': VERSION,
                'source': str(source.resolve()), 'target': str(target), 'pending': str(pending.resolve()),
                'backup': str(target.with_name('Syntax-backup-' + token + '.bak')), 'size': size,
                'sha256': digest, 'previous': previous}
        manifest = workspace / 'update.json'
        atomic_json(manifest, data)
        return manifest, data
    except Exception:
        if pending is not None:
            pending.unlink(missing_ok=True)
        source.unlink(missing_ok=True)
        raise
    finally:
        if downloaded:
            archive.unlink(missing_ok=True)

def launch_application(path):
    return subprocess.Popen([str(path)], cwd=str(Path(path).parent), close_fds=True,
                            env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'})

def replace_update_file(source, target):
    for attempt in range(100):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 99:
                raise
            time.sleep(0.1)

def wait_update_parent(pid, cancel, timeout=45):
    if sys.platform != 'win32':
        raise RuntimeError('Windows updater required')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return
        raise OSError('Cannot verify application exit')
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if Path(cancel).exists():
                raise RuntimeError('Update cancelled')
            result = kernel.WaitForSingleObject(handle, 100)
            if result == 0:
                return
            if result != 258:
                raise OSError('Application wait failed')
        raise TimeoutError('Application exit timed out')
    finally:
        kernel.CloseHandle(handle)

def read_update_manifest(path, directory):
    path = Path(path).resolve()
    updates = (Path(directory) / 'updates').resolve()
    if path.name != 'update.json' or path.parent.parent != updates or not re.fullmatch('[a-f0-9]{32}', path.parent.name):
        raise ValueError('Invalid update workspace')
    data = config_json(read_limited(path, 8192))
    if not isinstance(data, dict) or data.get('schema') != 1:
        raise ValueError('Invalid update manifest')
    if type(data.get('pid')) is not int or not 0 < data['pid'] <= 0xFFFFFFFF or data['pid'] == os.getpid():
        raise ValueError('Invalid update process')
    if not re.fullmatch('[a-f0-9]{32}', str(data.get('token', ''))):
        raise ValueError('Invalid update token')
    if version_key(data.get('version', '')) != version_key(VERSION) or version_key(data['version']) <= version_key(data.get('current', '')):
        raise ValueError('Update version mismatch')
    paths = {name: Path(data[name]).resolve() for name in ('source', 'target', 'pending', 'backup')}
    target = paths['target']
    if paths['source'] != path.parent / EXECUTABLE_NAME or target.name.lower() != EXECUTABLE_NAME.lower():
        raise ValueError('Invalid update target')
    if target.parent == path.parent or paths['pending'].parent != target.parent or paths['backup'].parent != target.parent:
        raise ValueError('Invalid update directory')
    if len(set(paths.values())) != 4 or not paths['pending'].name.startswith('Syntax-update-') or not paths['backup'].name.startswith('Syntax-backup-'):
        raise ValueError('Invalid update paths')
    for name in ('sha256', 'previous'):
        if not re.fullmatch('[a-f0-9]{64}', str(data.get(name, ''))):
            raise ValueError('Invalid update checksum')
    if type(data.get('size')) is not int or not 256 <= data['size'] <= MAX_UPDATE_BYTES:
        raise ValueError('Invalid update size')
    return data, paths, path.parent

def finish_update(manifest, directory=None, wait=None, launch=None):
    directory = Path(directory or data_directory())
    workspace = None
    paths = {}
    exited = moved = False
    data = {}
    launch = launch or launch_application
    try:
        data, paths, workspace = read_update_manifest(manifest, directory)
        executable_digest(paths['source'], data['size'], data['sha256'])
        executable_digest(paths['pending'], data['size'], data['sha256'])
        executable_digest(paths['target'], digest=data['previous'])
        atomic_json(workspace / 'ready.json', {'state': 'ready', 'token': data['token']})
        (wait or wait_update_parent)(data['pid'], workspace / 'cancel')
        exited = True
        if (workspace / 'cancel').exists():
            raise RuntimeError('Update cancelled')
        executable_digest(paths['target'], digest=data['previous'])
        if paths['backup'].exists():
            raise ValueError('Update backup already exists')
        replace_update_file(paths['target'], paths['backup'])
        moved = True
        replace_update_file(paths['pending'], paths['target'])
        executable_digest(paths['target'], data['size'], data['sha256'])
        try:
            atomic_json(directory / 'updates' / 'result.json', {'state': 'done', 'version': data['version']})
        except OSError:
            pass
        launch(paths['target'])
        try:
            paths['backup'].unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    except Exception as error:
        if moved and paths.get('backup', Path()).is_file():
            try:
                replace_update_file(paths['backup'], paths['target'])
            except OSError:
                pass
        if workspace is not None:
            report = {'state': 'error', 'token': data['token'], 'error': error_message(error)}
            try:
                atomic_json(workspace / 'ready.json', report)
                atomic_json(directory / 'updates' / 'result.json', report)
            except OSError:
                pass
        if paths.get('pending', Path()).is_file():
            try:
                paths['pending'].unlink()
            except OSError:
                pass
        if exited and paths.get('target', Path()).is_file():
            try:
                executable_digest(paths['target'], digest=data['previous'])
                launch(paths['target'])
            except (OSError, ValueError):
                pass
        return 1
if sys.platform == 'win32':
    import pymem
    import pymem.process
    PREFIX_SET = ['FFlag', 'DFFlag', 'FInt', 'DFInt', 'FFloat', 'DFFloat', 'FString', 'DFString', 'FLog', 'DFLog']
    _PREFIX_ORDER = sorted(PREFIX_SET, key=len, reverse=True)
    OFFSETS_URL = THEO_URL
    OFFSET_LINE_RE = re.compile(b'(?:inline\\s+constexpr\\s+)?uintptr_t\\s+([A-Za-z_][A-Za-z0-9_]{0,127})\\s*=\\s*0x([0-9a-fA-F]{1,8})')
    RVA_MIN = 1048576
    RVA_MAX = 268435456
    OFFSETS_CACHE_TTL = 600
    _IMPORT_OFFSETS_CACHE = {'at': 0.0, 'names': set(), 'version': ''}
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _ntdll = ctypes.WinDLL('ntdll', use_last_error=True)
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.VirtualProtectEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.VirtualProtectEx.restype = wintypes.BOOL
    _k32.WriteProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _k32.WriteProcessMemory.restype = wintypes.BOOL
    _k32.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _k32.ReadProcessMemory.restype = wintypes.BOOL
    _ntdll.NtWriteVirtualMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _ntdll.NtWriteVirtualMemory.restype = ctypes.c_long
    _ntdll.NtReadVirtualMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    _ntdll.NtReadVirtualMemory.restype = ctypes.c_long
    _ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.Module32FirstW.restype = wintypes.BOOL
    _k32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.Module32NextW.restype = wintypes.BOOL
    _k32.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    _k32.VirtualQueryEx.restype = ctypes.c_size_t

    class MEMORY_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p), ('AllocationProtect', wintypes.DWORD), ('PartitionId', wintypes.WORD), ('RegionSize', ctypes.c_size_t), ('State', wintypes.DWORD), ('Protect', wintypes.DWORD), ('Type', wintypes.DWORD)]

    class MODULEENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('th32ModuleID', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD), ('GlblcntUsage', wintypes.DWORD), ('ProccntUsage', wintypes.DWORD), ('modBaseAddr', ctypes.POINTER(ctypes.c_byte)), ('modBaseSize', wintypes.DWORD), ('hModule', wintypes.HMODULE), ('szModule', ctypes.c_wchar * 256), ('szExePath', ctypes.c_wchar * 260)]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.POINTER(ctypes.c_ulong)), ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]

    class PROCESS_BASIC_INFORMATION(ctypes.Structure):
        _fields_ = [('Reserved1', ctypes.c_void_p), ('PebBaseAddress', ctypes.c_void_p), ('Reserved2', ctypes.c_void_p * 2), ('UniqueProcessId', ctypes.c_void_p), ('Reserved3', ctypes.c_void_p)]
    TH32CS_SNAPPROCESS = 2
    TH32CS_SNAPMODULE = 8
    TH32CS_SNAPMODULE32 = 16
    INVALID_HANDLE = ctypes.c_void_p(-1).value
    PROCESS_VM_READ = 16
    PROCESS_VM_WRITE = 32
    PROCESS_VM_OPERATION = 8
    PROCESS_QUERY_LIMITED = 4096
    PROCESS_ACCESS_STEALTH = PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION
    PAGE_EXECUTE_READWRITE = 64
    MEM_COMMIT = 4096
    MEM_RESERVE = 8192
    _mem_lock = threading.RLock()

    def split_prefix(name):
        for p in _PREFIX_ORDER:
            if name.startswith(p):
                return (p, name[len(p):])
        return ('', name)

    def clean_flag_name(name):
        return split_prefix(name)[1]

    def fetch_importable_flag_names():
        if OFFSET_STORE is not None:
            return {clean_flag_name(name) for name in OFFSET_STORE.document()['flags']}
        identity = detect_roblox_version()
        now = time.time()
        if _IMPORT_OFFSETS_CACHE['names'] and _IMPORT_OFFSETS_CACHE.get('version') == identity['version'] and now - _IMPORT_OFFSETS_CACHE['at'] < OFFSETS_CACHE_TTL:
            return set(_IMPORT_OFFSETS_CACHE['names'])
        document = download_current_offsets(OFFSETS_URL, identity['version'], parse_theo)
        names = {clean_flag_name(name) for name in document['flags']}
        _IMPORT_OFFSETS_CACHE['at'] = now
        _IMPORT_OFFSETS_CACHE['names'] = names
        _IMPORT_OFFSETS_CACHE['version'] = identity['version']
        return set(names)

    def get_screen_center():
        try:
            u = ctypes.windll.user32
            u.SetProcessDPIAware()
            return (u.GetSystemMetrics(0), u.GetSystemMetrics(1))
        except Exception:
            return (1920, 1080)
    _proc_cache = {'at': 0.0, 'pids': []}

    def find_roblox_processes():
        now = time.time()
        if now - _proc_cache['at'] < 1:
            return _proc_cache['pids']
        pids = []
        try:
            for p in pymem.process.list_processes():
                if p.th32ProcessID and p.szExeFile.decode('utf-8', 'ignore').lower() == 'robloxplayerbeta.exe':
                    pids.append(p.th32ProcessID)
        except Exception:
            pass
        _proc_cache['at'] = now
        _proc_cache['pids'] = pids
        return pids

    class AdvancedInjector:

        def __init__(self, pid, console, read_only=False):
            self.pid = pid
            self._h_process = None
            self.base_address = 0
            self.is_attached = False
            self.attach_time = time.time()
            self.offsets = {}
            self.offsets_fetched_at = 0.0
            self._live_addrs = {}
            self._live_addrs_pid = None
            self._locked_attrs = set()
            self._locked_attrs_pid = None
            self._locked_value_ptrs = set()
            self._locked_value_ptrs_pid = None
            self._verify_lock_running = False
            self.console = console
            self.read_only = read_only
            self.sections = []
            self.image_size = 0
            self.identity = {}
            if struct.calcsize('P') != 8:
                raise RuntimeError('64-bit Python required')
            if not self.open_process_for_write(write_access=not read_only):
                raise RuntimeError('Roblox process access denied')
            try:
                if not self.get_roblox_base():
                    raise RuntimeError('Roblox base unavailable')
                self._load_image()
            except Exception:
                self.close()
                raise

        def open_process_for_write(self, write_access=True):
            if not self.pid:
                return False
            if self._h_process:
                return True
            access = PROCESS_VM_READ | PROCESS_QUERY_LIMITED | 1024
            if write_access:
                access |= PROCESS_VM_WRITE | PROCESS_VM_OPERATION
            ladder = [access]
            last_err = 0
            for access in ladder:
                h = _k32.OpenProcess(access, False, self.pid)
                if h:
                    self._h_process = h
                    self.is_attached = True
                    return True
                last_err = ctypes.get_last_error()
            self.console(f'[!] OpenProcess failed (err {last_err})')
            return False

        def alive(self):
            if not self._h_process or not self.is_attached:
                return False
            code = wintypes.DWORD()
            return bool(_k32.GetExitCodeProcess(self._h_process, ctypes.byref(code)) and code.value == 259)

        def read(self, address, size):
            if not self._h_process or not 0 < size <= 1024 * 1024 or (not 65536 <= address < 1 << 47):
                return None
            with _mem_lock:
                buffer = ctypes.create_string_buffer(size)
                count = ctypes.c_size_t()
                ok = _k32.ReadProcessMemory(self._h_process, ctypes.c_void_p(address), buffer, size, ctypes.byref(count))
                return buffer.raw if ok and count.value == size else None

        def _load_image(self):
            dos = self.read(self.base_address, 64)
            if not dos or dos[:2] != b'MZ':
                raise ValueError('Invalid Roblox image')
            pe_offset = struct.unpack_from('<I', dos, 60)[0]
            if not 64 <= pe_offset <= 65536:
                raise ValueError('Invalid PE header')
            header = self.read(self.base_address + pe_offset, 264)
            if not header or header[:4] != b'PE\x00\x00' or struct.unpack_from('<H', header, 4)[0] != 34404:
                raise ValueError('64-bit Roblox required')
            count = struct.unpack_from('<H', header, 6)[0]
            timestamp = struct.unpack_from('<I', header, 8)[0]
            optional_size = struct.unpack_from('<H', header, 20)[0]
            if not 1 <= count <= 96 or not 112 <= optional_size <= 4096 or struct.unpack_from('<H', header, 24)[0] != 523:
                raise ValueError('Invalid image sections')
            self.image_size = struct.unpack_from('<I', header, 80)[0]
            if not 65536 <= self.image_size <= 2147483648:
                raise ValueError('Invalid image size')
            raw = self.read(self.base_address + pe_offset + 24 + optional_size, count * 40)
            if not raw:
                raise ValueError('Image sections unreadable')
            for index in range(count):
                size, rva, raw_size = struct.unpack_from('<III', raw, index * 40 + 8)
                characteristics = struct.unpack_from('<I', raw, index * 40 + 36)[0]
                size = max(size, raw_size)
                if rva < 4096 or rva + size > self.image_size:
                    raise ValueError('Invalid image section bounds')
                self.sections.append({'rva': rva, 'size': size, 'writable': bool(characteristics & 2147483648), 'executable': bool(characteristics & 536870912)})
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if not _k32.QueryFullProcessImageNameW(self._h_process, 0, path, ctypes.byref(length)):
                raise RuntimeError('Roblox version unreadable')
            directories = re.split(r'[\\/]', path.value)[:-1]
            version = next((part.lower() for part in reversed(directories)
                if re.fullmatch('version-[a-f0-9]{8,64}', part, re.I)), '')
            self.identity = {'version': version, 'timestamp': timestamp, 'image_size': self.image_size}

        def is_data_address(self, address, size=1):
            rva = address - self.base_address
            return any((section['writable'] and (not section['executable']) and (section['rva'] <= rva) and (rva + size <= section['rva'] + section['size']) for section in self.sections))

        def get_roblox_base(self):
            if self.base_address:
                return self.base_address
            if not self._h_process and (not self.open_process_for_write()):
                pass
            if self._h_process:
                try:
                    pbi = PROCESS_BASIC_INFORMATION()
                    rl = ctypes.c_ulong(0)
                    st = _ntdll.NtQueryInformationProcess(self._h_process, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(rl))
                    if st == 0 and pbi.PebBaseAddress:
                        buf = ctypes.create_string_buffer(8)
                        br = ctypes.c_size_t(0)
                        rd = _ntdll.NtReadVirtualMemory(self._h_process, ctypes.c_void_p(pbi.PebBaseAddress + 16), buf, 8, ctypes.byref(br))
                        if rd == 0 and br.value == 8:
                            self.base_address = struct.unpack('<Q', buf.raw[:8])[0]
                            self.console(f'[+] Roblox base (PEB): 0x{self.base_address:X}')
                            return self.base_address
                except Exception:
                    pass
            try:
                snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, self.pid)
                if snap and snap != INVALID_HANDLE:
                    me = MODULEENTRY32W()
                    me.dwSize = ctypes.sizeof(MODULEENTRY32W)
                    if _k32.Module32FirstW(snap, ctypes.byref(me)):
                        while True:
                            if me.szModule.lower() == 'robloxplayerbeta.exe':
                                self.base_address = ctypes.cast(me.modBaseAddr, ctypes.c_void_p).value or 0
                                _k32.CloseHandle(snap)
                                self.console(f'[+] Roblox base (Toolhelp32): 0x{self.base_address:X}')
                                return self.base_address
                            if not _k32.Module32NextW(snap, ctypes.byref(me)):
                                break
                    _k32.CloseHandle(snap)
            except Exception as e:
                self.console(f'[!] get_roblox_base error: {e}')
            return 0

        def fetch_offsets(self, force=False):
            try:
                if OFFSET_STORE is not None:
                    document = OFFSET_STORE.document(identity=self.identity, force=force, process_id=self.pid)
                else:
                    version = self.identity.get('version', '')
                    if not isinstance(version, str) or not re.fullmatch('version-[a-fA-F0-9]{8,64}', version):
                        raise ValueError('Roblox version unavailable')
                    document = download_current_offsets(OFFSETS_URL, version, parse_theo)
                if not matches_identity(document, self.identity):
                    raise ValueError('Offsets mismatch; dump this version')
                offsets = {}
                for name, rva in document['flags'].items():
                    if self.is_data_address(self.base_address + rva):
                        clean = clean_flag_name(name)
                        if clean in offsets and offsets[clean] != rva:
                            raise ValueError('Ambiguous offsets')
                        offsets[clean] = rva
                if not offsets:
                    raise ValueError('No writable flag offsets')
                self.offsets = offsets
                self.offsets_fetched_at = time.monotonic()
                return True
            except Exception as error:
                self.console(f'[!] {error}')
                self.offsets = {}
                raise

        def query_region(self, addr):
            if not self._h_process and (not self.open_process_for_write()):
                return None
            mbi = MEMORY_BASIC_INFORMATION()
            if not _k32.VirtualQueryEx(self._h_process, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
                return None
            return {'base': mbi.BaseAddress or 0, 'alloc_base': mbi.AllocationBase or 0, 'size': mbi.RegionSize, 'state': mbi.State, 'protect': mbi.Protect, 'type': mbi.Type}

        def scan_live_flags(self, names=None, force_rescan=False):
            with _mem_lock:
                if not force_rescan and self._live_addrs_pid == self.pid and self._live_addrs:
                    return self._live_addrs
                if not self.is_attached:
                    return {}
                base = self.get_roblox_base()
                if not base:
                    return {}
                clean_targets = {clean_flag_name(n) for n in names} if names else None
                wanted = self.offsets if clean_targets is None else {k: v for k, v in self.offsets.items() if k in clean_targets}
                live = {}
                for clean, rva in wanted.items():
                    live[clean] = [{'abs_addr': base + rva, 'full_name': clean, 'type': 'unknown', 'source': 'offsets'}]
                self._live_addrs = live
                self._live_addrs_pid = self.pid
                self.console(f'[+] Live flags: {len(live)}')
                return live

        def get_live_flag_address(self, name):
            with _mem_lock:
                if self._live_addrs_pid != self.pid:
                    return None
                return self._live_addrs.get(clean_flag_name(name)) or self._live_addrs.get(name)

        def read_flag_at_address(self, flag_type, abs_addr):
            if not self._h_process:
                return None
            if flag_type in ('bool', 'log'):
                size = 1
            elif flag_type in ('int', 'float'):
                size = 4
            else:
                return None
            if not self.is_data_address(abs_addr, size):
                return None
            buf = ctypes.create_string_buffer(size)
            br = ctypes.c_size_t(0)
            st = _ntdll.NtReadVirtualMemory(self._h_process, ctypes.c_void_p(abs_addr), buf, ctypes.c_size_t(size), ctypes.byref(br))
            if st == 0 and br.value == size:
                if flag_type == 'bool':
                    if buf.raw[0] not in (0, 1):
                        return None
                    return 'true' if buf.raw[0] else 'false'
                if flag_type == 'log':
                    return str(buf.raw[0])
                if flag_type == 'int':
                    return str(struct.unpack('<i', buf.raw[:4])[0])
                value = struct.unpack('<f', buf.raw[:4])[0]
                return repr(value) if math.isfinite(value) else None
            return None

        def write_flag_at_address(self, flag_type, abs_addr, value):
            if not self._h_process:
                return (False, 'No process handle')
            if flag_type == 'bool':
                text = str(value).strip().lower()
                if text not in ('true', 'false', '1', '0', 'yes', 'no'):
                    return (False, 'Invalid boolean')
                val = text in ('true', '1', 'yes')
                data = struct.pack('<B', 1 if val else 0)
            elif flag_type == 'int':
                try:
                    v = int(value)
                    data = struct.pack('<i', v)
                except (ValueError, struct.error):
                    return (False, f'Invalid int: {value}')
            elif flag_type == 'log':
                try:
                    data = struct.pack('<B', int(value))
                except (ValueError, struct.error):
                    return (False, 'Invalid log level')
            elif flag_type == 'float':
                try:
                    number = float(value)
                    if not math.isfinite(number):
                        return (False, 'Invalid float')
                    data = struct.pack('<f', number)
                except (ValueError, OverflowError, struct.error):
                    return (False, f'Invalid float: {value}')
            elif flag_type == 'string':
                return (False, 'Live string replacement unsupported')
            else:
                return (False, f'Unsupported type: {flag_type}')
            return self._write_raw(abs_addr, data)

        def _write_raw(self, abs_addr, data):
            with _mem_lock:
                if len(data) not in (1, 4) or (len(data) == 4 and abs_addr % 4) or self.read_only or (not self.alive()) or (not self.is_data_address(abs_addr, len(data))):
                    return (False, 'Invalid process or address')
                info = self.query_region(abs_addr)
                if not info or info['state'] != MEM_COMMIT or info['protect'] not in (4, 8) or (abs_addr + len(data) > info['base'] + info['size']):
                    return (False, 'Flag memory is not writable')
                size = len(data)
                buf = ctypes.create_string_buffer(data)
                bw = ctypes.c_size_t(0)
                st = _ntdll.NtWriteVirtualMemory(self._h_process, ctypes.c_void_p(abs_addr), ctypes.byref(buf), ctypes.c_size_t(size), ctypes.byref(bw))
                if st == 0 and bw.value == size:
                    return (True, f'OK|NtWrite (0x{abs_addr:X})')
                return (False, f'Write failed: 0x{abs_addr:X}; status=0x{st & 4294967295:08X}')

        def close(self):
            self._verify_lock_running = False
            with _mem_lock:
                if self._h_process:
                    _k32.CloseHandle(self._h_process)
                    self._h_process = None
                self.is_attached = False

    class FlagManager:

        def __init__(self, console_cb):
            self.console = console_cb
            self.injector = None
            self.active_flags = {}
            self.running = False
            self.turbo_thread = None
            self.injection_active = False

        def stop(self):
            self.running = False
            self.injection_active = False
            t = self.turbo_thread
            if t and t.is_alive():
                t.join(timeout=0.2)

class _ReleaseEngine:

    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name) from None
PREFIXES = ('DFFlag', 'FFlag', 'DFFloat', 'FFloat', 'DFString', 'FString', 'DFInt', 'FInt', 'DFLog', 'FLog')
MAX_FLAGS = 5000

def flag_parts(name):
    name = str(name).strip()
    if not re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,159}', name):
        raise ValueError('Invalid FFlag name')
    for prefix in PREFIXES:
        if name.startswith(prefix):
            if name == prefix:
                raise ValueError('Missing FFlag name')
            return (prefix, name[len(prefix):])
    return ('', name)

def flag_type(name, value):
    prefix, _ = flag_parts(name)
    if 'String' in prefix:
        return 'string'
    if 'Float' in prefix:
        return 'float'
    if 'Log' in prefix:
        return 'log'
    if 'Int' in prefix:
        return 'int'
    if 'Flag' in prefix:
        return 'bool'
    text = str(value).strip().lower()
    if text in ('true', 'false'):
        return 'bool'
    try:
        int(text)
        return 'int'
    except ValueError:
        try:
            float(text)
            return 'float'
        except ValueError:
            return 'string'

def normalize_flag(name, value, enabled=True, source='raw'):
    if isinstance(value, (dict, list)) or value is None:
        raise ValueError('Invalid FFlag value')
    prefix, suffix = flag_parts(name)
    value = str(value).lower() if isinstance(value, bool) else str(value)
    if len(value.encode('utf-8')) > 4096:
        raise ValueError('FFlag value too long')
    kind = flag_type(name, value)
    if kind == 'bool' and value.strip().lower() not in ('true', 'false', '1', '0', 'yes', 'no'):
        raise ValueError('Use true or false')
    if kind in ('int', 'log'):
        try:
            number = int(value)
        except ValueError:
            raise ValueError('Invalid integer') from None
        if kind == 'log' and (not 0 <= number <= 255):
            raise ValueError('Log level: 0–255')
        if kind == 'int' and (not -2147483648 <= number <= 2147483647):
            raise ValueError('32-bit integer required')
    if kind == 'float':
        import math
        try:
            number = float(value)
        except ValueError:
            raise ValueError('Invalid number') from None
        if not math.isfinite(number) or abs(number) > 3.402823466e+38:
            raise ValueError('Invalid number')
    return {'name': prefix + suffix, 'prefix': prefix, 'suffix': suffix, 'value': value, 'type': kind, 'enabled': bool(enabled), 'source': source}

def flag_error_message(name, error):
    label = str(name).strip() or 'FFlag'
    return f'{label}: {error}'

def scalar_value(kind, value):
    if kind == 'bool':
        return 'true' if str(value).strip().lower() in ('true', '1', 'yes') else 'false'
    if kind in ('int', 'log'):
        return str(int(value))
    if kind == 'float':
        return repr(struct.unpack('<f', struct.pack('<f', float(value)))[0])
    raise ValueError('Unsupported scalar type')

class LockFController:

    def __init__(self, logger, engine=None, platform=None):
        self.log = logger
        self.engine = engine
        self.platform = sys.platform if platform is None else platform
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._rows = []
        self._generation = 0
        self._applied_generation = -1
        self._manager = None
        self._pid = 0
        self._originals = {}
        self._applied_values = {}
        self._lock_threads = []
        self._retry_at = 0.0
        self._refresh_offsets = False
        self._flag_retry_at = 0.0
        self._LockF = True
        self._pending_apply = 0
        self._request_serial = 0
        self._LockF_blocked = False
        self._suspended = False
        self._uninject_requested = False
        self._last_write_at = 0.0
        self._last_write_generation = -1
        self._settle_seconds = 3 if engine is None else 0
        self._seen_pids = {}
        self._state = {'state': 'waiting', 'pid': 0, 'applied': 0, 'failed': 0, 'error': '', 'flags': {}, 'offsets': 0}

    def set_flags(self, rows):
        with self._lock:
            if rows == self._rows:
                return
            self._rows = copy.deepcopy(rows)
            self._generation += 1
            self._LockF_blocked = False
        self._wake.set()

    def set_LockF(self, enabled):
        with self._lock:
            enabled = bool(enabled)
            if enabled != self._LockF:
                self._LockF = enabled
                if enabled:
                    self._LockF_blocked = False
        self._wake.set()

    def request_apply(self):
        if self._stop.is_set():
            raise RuntimeError('Application is closing')
        with self._lock:
            if self._uninject_requested:
                raise RuntimeError('Un-Inject is in progress')
            if self._suspended and self._originals:
                raise RuntimeError('Restore remaining FFlags first')
            self._suspended = False
            self._request_serial += 1
            self._pending_apply = self._request_serial
            self._LockF_blocked = False
            self._retry_at = 0
        self._wake.set()

    def request_uninject(self):
        with self._lock:
            if self._stop.is_set():
                raise RuntimeError('Application is closing')
            if self._uninject_requested:
                return
            self._suspended = True
            self._uninject_requested = True
            self._generation += 1
            self._pending_apply = 0
            self._retry_at = 0
            self._status(state='restoring', error='')
        self._wake.set()

    def _finish_request(self, request):
        with self._lock:
            if self._pending_apply == request:
                self._pending_apply = 0

    def snapshot(self, after=-1):
        with self._lock:
            return copy.deepcopy(self._state) if after != self._state.get('revision', 0) else None

    def _status(self, **values):
        with self._lock:
            if any((self._state.get(key) != value for key, value in values.items())):
                self._state.update(values)
                self._state['revision'] = self._state.get('revision', 0) + 1

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name='syntax-LockF', daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=12)
        return not self._thread or not self._thread.is_alive()

    def offsets(self, force=False):
        if self.engine is None:
            raise RuntimeError('Windows required')
        if force:
            self.engine._IMPORT_OFFSETS_CACHE['at'] = 0
        names = self.engine.fetch_importable_flag_names()
        return sorted(names, key=str.casefold)

    def refresh(self):
        with self._lock:
            self._generation += 1
            self._refresh_offsets = True
        self._retry_at = 0
        self._wake.set()

    def _stop_turbo(self):
        if self._manager:
            self._manager.stop()
            thread = self._manager.turbo_thread
            if thread and thread.is_alive():
                thread.join(timeout=6)
                if thread.is_alive():
                    raise RuntimeError('Worker still running')

    def _restore(self, names, strict=False):
        if not self._manager or not self._manager.injector:
            return
        injector = self._manager.injector
        for name in names:
            record = self._originals.get(name)
            if record is None:
                continue
            kind, address, original = record
            current = injector.read_flag_at_address(kind, address)
            previous = self._applied_values.get(name)
            if current is None:
                self.log(f'[!] Restore unavailable: {name}')
                continue
            if current == original:
                self._originals.pop(name, None)
                self._applied_values.pop(name, None)
                continue
            if previous is None or current != previous[2]:
                if strict:
                    self.log(f'[!] Restore conflict: {name}')
                else:
                    self._originals.pop(name, None)
                    self._applied_values.pop(name, None)
                continue
            ok, detail = injector.write_flag_at_address(kind, address, original)
            if ok and injector.read_flag_at_address(kind, address) == original:
                del self._originals[name]
                self._applied_values.pop(name, None)
            else:
                self.log(f'[!] Restore failed: {name}')

    def _uninject(self):
        try:
            self._stop_turbo()
            injector = self._manager.injector if self._manager else None
            if injector and injector.alive():
                injector._verify_lock_running = False
                for thread in self._lock_threads:
                    thread.join(timeout=6)
                    if thread.is_alive():
                        raise RuntimeError('FFlag worker still running')
                with self.engine._mem_lock:
                    self._restore(list(self._originals), strict=True)
                if self._originals:
                    raise RuntimeError('FFlag restore incomplete')
            self._disconnect()
            self._status(state='un-injected', pid=0, applied=0, failed=0, flags={}, error='', remaining=0)
            self.log('[+] FFlags un-injected')
        except Exception as error:
            self.log('[!] Un-Inject failed: ' + str(error))
            self._status(state='restore-failed', error=str(error), remaining=len(self._originals))
        finally:
            with self._lock:
                self._uninject_requested = False

    def _disconnect(self, restore=False):
        injector = self._manager.injector if self._manager else None
        try:
            if self._manager:
                self._stop_turbo()
            if injector:
                injector._verify_lock_running = False
                for thread in self._lock_threads:
                    thread.join(timeout=6)
                if restore:
                    with self.engine._mem_lock:
                        self._restore(list(self._originals))
        except Exception as error:
            self.log(f'[!] Cleanup failed: {error}')
        finally:
            try:
                if injector:
                    injector.close()
            except Exception as error:
                self.log(f'[!] Close failed: {error}')
            self._manager = None
            self._pid = 0
            self._originals.clear()
            self._applied_values.clear()
            self._lock_threads.clear()
            self._applied_generation = -1

    def _connect(self, pid):
        self._status(state='connecting', error='', pid=pid)
        manager = self.engine.FlagManager(self.log)
        try:
            manager.injector = self.engine.AdvancedInjector(pid, self.log)
            if not manager.injector.get_roblox_base():
                raise RuntimeError('Roblox address unavailable')
            if not manager.injector.fetch_offsets() or not manager.injector.offsets:
                raise RuntimeError('Offsets unavailable')
        except Exception:
            if manager.injector:
                manager.injector.close()
            raise
        self._manager = manager
        self._pid = pid
        self.log(f'[+] Roblox ready: {pid}')

    def _apply(self, rows, generation, force=False):
        with self._lock:
            if generation != self._generation or self._stop.is_set() or self._suspended or not force and not self._LockF:
                return
        self._stop_turbo()
        manager = self._manager
        injector = manager.injector
        self._status(state='applying', error='')
        selected = {r['name']: r for r in rows if r.get('enabled', True)}
        old_names = set(self._originals)
        with self.engine._mem_lock:
            self._restore(old_names - set(selected))
            live = injector.scan_live_flags(list(selected), force_rescan=True)
            active, results = ({}, {})
            applied = failed = 0
            completed = True
            for row in rows:
                with self._lock:
                    if self._stop.is_set() or self._suspended or generation != self._generation or not force and not self._LockF:
                        completed = False
                        break
                name, kind = (row['name'], row['type'])
                if not row.get('enabled', True):
                    results[name] = 'disabled'
                    continue
                if row.get('needs_type') or not row.get('prefix'):
                    results[name] = 'unknown'
                    failed += 1
                    continue
                if kind == 'string':
                    results[name] = 'unsupported'
                    failed += 1
                    continue
                clean = self.engine.clean_flag_name(name)
                entries = live.get(clean, [])
                if not entries:
                    results[name] = 'missing'
                    failed += 1
                    continue
                success = False
                expected = scalar_value(kind, row['value'])
                for entry in entries:
                    address = entry['abs_addr']
                    previous = self._applied_values.get(name)
                    if not force and previous and previous[:2] == (kind, row['value']) and (self._originals.get(name, ())[:2] == (kind, address)):
                        success = True
                        continue
                    current = injector.read_flag_at_address(kind, address)
                    if current is None:
                        continue
                    original = self._originals.get(name)
                    if original is not None and original[:2] != (kind, address):
                        self._restore([name])
                        if name in self._originals:
                            self.log(f'[!] {name} · Restore failed')
                            continue
                    if name not in self._originals:
                        self._originals[name] = (kind, address, current)
                    if current == expected:
                        self._applied_values[name] = (kind, row['value'], current)
                        success = True
                        continue
                    ok, detail = injector.write_flag_at_address(kind, address, row['value'])
                    if ok:
                        self._applied_values[name] = (kind, row['value'], expected)
                        self._last_write_at = time.monotonic()
                        self._last_write_generation = generation
                        readback = injector.read_flag_at_address(kind, address)
                        if readback == expected:
                            success = True
                            self._applied_values[name] = (kind, row['value'], readback)
                        else:
                            self.log(f'[!] {name} · Verification changed')
                    else:
                        detail = str(detail).split('; applied via JSON', 1)[0]
                        self.log(f'[!] {name} · {detail}')
                results[name] = 'applied' if success else 'failed'
                if success:
                    applied += 1
                    active[clean] = dict(row)
                else:
                    failed += 1
            manager.active_flags = active
        manager.injection_active = bool(active)
        self._applied_generation = generation if completed else -1
        self._flag_retry_at = 0
        self._status(state='active' if applied and (not failed) else 'partial' if applied else 'error', pid=self._pid, applied=applied, failed=failed, flags=results, offsets=len(injector.offsets), error='' if applied else 'FFlags not applied')
        if not completed:
            self._status(state='pending', error='Apply pending')
        self.log(f'[=] Applied: {applied}. Failed: {failed}')

    def _tick(self):
        with self._lock:
            uninject, suspended = self._uninject_requested, self._suspended
            rows, generation = (self._rows, self._generation)
            LockF, request = (self._LockF, self._pending_apply)
        if uninject:
            self._uninject()
            return
        if suspended:
            return
        pids = self.engine.find_roblox_processes()
        now = time.monotonic()
        self._seen_pids = {pid: self._seen_pids.get(pid, now) for pid in pids[:32]}
        if self._pid and (self._pid not in pids or not self._manager.injector.alive()):
            if self._last_write_at and time.monotonic() - self._last_write_at < 10 and self._last_write_generation == generation:
                with self._lock:
                    self._LockF_blocked = True
                self.log('[!] Lock FFlags paused')
            self._disconnect()
            self._status(state='waiting', pid=0, applied=0, failed=0, flags={}, error='')
        if self._LockF_blocked and not request:
            self._status(state='paused', pid=0, applied=0, failed=0, flags={}, error='Review flags; click Apply')
            return
        if not pids:
            self._status(state='waiting', pid=0, applied=0, failed=0, flags={}, error='')
            return
        if not LockF and not request:
            if generation != self._applied_generation:
                self._status(state='pending', pid=pids[0], error='Apply pending')
            return
        if not request and not self._manager and now - self._seen_pids[pids[0]] < self._settle_seconds:
            self._status(state='settling', pid=pids[0], error='Waiting for client startup')
            return
        enabled = any((row.get('enabled', True) for row in rows))
        if not enabled:
            if self._manager:
                self._disconnect(restore=True)
            self._status(state='ready', pid=pids[0], applied=0, failed=0, error='', flags={row['name']: 'disabled' for row in rows})
            self._finish_request(request)
            return
        if not self._manager:
            self._connect(pids[0])
        with self._lock:
            refresh = self._refresh_offsets
            self._refresh_offsets = False
        if refresh:
            self._stop_turbo()
            self._restore(list(self._originals))
            if self._originals:
                raise RuntimeError('Could not restore previous FFlags')
            self._applied_values.clear()
            if not self._manager.injector.fetch_offsets(force=True):
                raise RuntimeError('Offset refresh failed')
        with self._lock:
            rows, generation = (self._rows, self._generation)
            LockF, current_request = (self._LockF, self._pending_apply)
        if self._stop.is_set():
            return
        if not LockF and not current_request:
            self._status(state='pending', pid=pids[0], error='Apply pending')
            return
        request = current_request
        if not any((row.get('enabled', True) for row in rows)):
            self._disconnect(restore=True)
            self._status(state='ready', pid=pids[0], applied=0, failed=0, error='', flags={row['name']: 'disabled' for row in rows})
            self._finish_request(request)
            return
        if generation != self._applied_generation or request:
            self._apply(rows, generation, force=bool(request))
            self._finish_request(request)

    def _run(self):
        if self.platform != 'win32' and self.engine is None:
            self._status(state='unsupported', error='Windows required')
            return
        try:
            if self.engine is None:
                self.engine = _ReleaseEngine()
                self.engine._k32.VirtualQueryEx.argtypes = [self.engine.wintypes.HANDLE, self.engine.ctypes.c_void_p, self.engine.ctypes.POINTER(self.engine.MEMORY_BASIC_INFORMATION), self.engine.ctypes.c_size_t]
            while not self._stop.is_set():
                self._wake.wait(1.5)
                self._wake.clear()
                if self._stop.is_set():
                    break
                if time.monotonic() < self._retry_at:
                    continue
                try:
                    self._tick()
                except Exception as error:
                    self.log(f'[!] {error}')
                    self._disconnect(restore=True)
                    self._status(state='error', pid=0, applied=0, failed=0, flags={}, error=str(error))
                    self._retry_at = time.monotonic() + 5
        except Exception as error:
            self.log(f'[!] Connection failed: {error}')
            self._status(state='error', error=str(error))
        finally:
            self._disconnect(restore=True)
URL = THEO_URL
MAX_BYTES = 4 * 1024 * 1024
CACHE_SECONDS = 600
OFFSET_RE = re.compile('uintptr_t\\s+([A-Za-z_][A-Za-z0-9_]{0,159})\\s*=\\s*0x([0-9a-fA-F]{1,16})')
NAMESPACE_RE = re.compile('namespace\\s+FFlags\\s*\\{(.*?)^\\s*\\}', re.S | re.M)

def parse_catalog(source):
    if len(source.encode('utf-8')) > MAX_BYTES:
        raise ValueError('Catalog too large')
    section = NAMESPACE_RE.search(source)
    if not section:
        raise ValueError('FFlags namespace missing')
    entries = {}
    for name, address in OFFSET_RE.findall(section.group(1)):
        address = int(address, 16)
        if 1048576 <= address <= 268435456:
            entries[name] = {'name': name, 'rva': hex(address)}
    if not entries:
        raise ValueError('No FFlags found')
    return sorted(entries.values(), key=lambda item: item['name'].casefold())

FLAG_VALUES_URL = 'https://raw.githubusercontent.com/MaximumADHD/Roblox-FFlag-Tracker/refs/heads/main/PCDesktopClient.json'

class FlagDefaults:

    def __init__(self, directory, get=None):
        self.path = Path(directory) / 'flag-defaults.json'
        self.get = get
        self.cancel = threading.Event()
        self.lock = threading.RLock()
        self.values = {}
        self.checked = -math.inf
        self.error = ''

    @staticmethod
    def parse(content):
        document = config_json(content)
        if not isinstance(document, dict) or not 1 <= len(document) <= MAX_OFFSETS:
            raise ValueError('Invalid flag defaults')
        values, shared = {}, {}
        for name, value in document.items():
            if not isinstance(name, str) or not NAME_RE.fullmatch(name) or value is None or isinstance(value, (dict, list)):
                continue
            if isinstance(value, float) and not math.isfinite(value):
                continue
            text = str(value).lower() if isinstance(value, bool) else str(value)
            if len(text.encode('utf-8')) <= 4096:
                values[name] = shared.setdefault(text, text)
        if not values:
            raise ValueError('Empty flag defaults')
        return values

    def load(self, force=False):
        with self.lock:
            if self.cancel.is_set():
                raise RuntimeError('Download cancelled')
            if not force and time.monotonic() - self.checked < CACHE_SECONDS:
                return
            self.checked = time.monotonic()
            try:
                values = self.parse(download(FLAG_VALUES_URL, self.get, self.cancel))
                try:
                    atomic_json(self.path, values, indent=None)
                except OSError as error:
                    logging.getLogger('syntax').warning('Defaults cache failed: %s', error)
                self.error = ''
            except (OSError, ValueError, RuntimeError, requests.RequestException) as error:
                if self.cancel.is_set():
                    raise
                self.error = 'Default values unavailable'
                if self.values:
                    return
                try:
                    values = self.parse(read_limited(self.path, DOWNLOAD_MAX_BYTES))
                except (OSError, ValueError):
                    values = {}
            self.values = values

    def find(self, name, prefix=''):
        with self.lock:
            if name in self.values:
                return name, self.values[name]
            own_prefix, clean = flag_parts(name)
            if own_prefix:
                return None
            if prefix and prefix + clean in self.values:
                return prefix + clean, self.values[prefix + clean]
            matches = [name for name in (clean, *(prefix + clean for prefix in SOURCE_PREFIXES))
                if name in self.values and source_clean_name(name) == clean]
            if len(matches) == 1:
                return matches[0], self.values[matches[0]]
            return None

class FlagNames(Set):

    def __init__(self, offsets):
        self.offsets = offsets

    @classmethod
    def _from_iterable(cls, values):
        return frozenset(values)

    def __contains__(self, name):
        return isinstance(name, str) and (any(prefix + name in self.offsets for prefix in PREFIXES)
            or name in self.offsets and not name.startswith(PREFIXES))

    def __iter__(self):
        return iter({flag_parts(name)[1] for name in self.offsets})

    def __len__(self):
        return len({flag_parts(name)[1] for name in self.offsets})

class OffsetCatalog:

    def __init__(self, get=None, store=None):
        self._get = get
        self.store = store
        self._lock = threading.RLock()
        self._names = []
        self._offsets = {}
        self._at = 0
        self.known_names = None
        self.revision = 0
        self._store_revision = -1
        self.version = ''

    def _load(self, force=False):
        try:
            identity = self.store.target_identity() if self.store and hasattr(self.store, 'target_identity') else detect_roblox_version() if self.store is None else None
            version = identity['version'] if identity else self.version
            cache_seconds = 30 if getattr(self.store, 'source', None) == 'theo' and self.store.snapshot()['source'] == 'local' else CACHE_SECONDS
            if self._names and not force and self.version == version and time.monotonic() - self._at < cache_seconds and (self.store is None or self._store_revision == self.store.revision):
                return
            if self.store:
                document = self.store.document(identity=identity, force=force) if identity else self.store.document(force=force)
                self._store_revision = self.store.revision
            else:
                document = download_current_offsets(URL, identity['version'], parse_theo, self._get)
            offsets = document['flags']
        except (OSError, ValueError, RuntimeError, requests.RequestException):
            if self._names or self.known_names is not None:
                self.revision += 1
            self._names = []
            self._offsets = {}
            self.known_names = None
            self.version = ''
            self._at = 0
            raise
        self._offsets = offsets
        self.version = document.get('version', '')
        self._names = sorted(offsets, key=str.casefold)
        self.known_names = FlagNames(offsets)
        self.revision += 1
        self._at = time.monotonic()

    def entries(self, force=False):
        with self._lock:
            self._load(force)
            return [{'name': name, 'rva': hex(self._offsets[name])} for name in self._names]

    def refresh(self, force=False):
        with self._lock:
            self._load(force)

    def find(self, name):
        with self._lock:
            self._load()
            return {'name': name, 'rva': hex(self._offsets[name])} if name in self._offsets else None

    def search(self, query='', page=0, limit=60, force=False):
        query = str(query).strip().casefold()[:160]
        page, limit = (max(0, int(page)), max(1, min(100, int(limit))))
        start = page * limit
        with self._lock:
            self._load(force)
            if query:
                names = []
                total = 0
                for name in self._names:
                    if query in name.casefold():
                        if start <= total < start + limit:
                            names.append(name)
                        total += 1
            else:
                names = self._names[start:start + limit]
                total = len(self._names)
            return {'items': [{'name': name, 'rva': hex(self._offsets[name])} for name in names], 'total': total, 'count': len(self._names), 'page': page, 'more': start + limit < total, 'version': self.version}
APP_NAME = 'Syntax'
DISPLAY_VERSION = 'v' + (VERSION[:-2] if VERSION.endswith('.0') else VERSION)
DISCORD_URL = 'https://discord.gg/98HWke3zMg'
DISCORD_APP_ID = '1552123891118243901'
RESOURCES = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
MAX_IMPORT_BYTES = 4 * 1024 * 1024
AUTO_UPDATE_INTERVAL = 30

def error_message(error):
    if isinstance(error, json.JSONDecodeError):
        return 'Invalid JSON'
    if isinstance(error, OSError):
        return 'File operation failed'
    message = str(error)
    return message if len(message.split()) <= 4 else 'Operation failed'

def validate_lua_source(source):
    if not isinstance(source, str) or '\x00' in source:
        raise ValueError('Invalid Lua source')
    if len(source.encode('utf-8')) > 65536:
        raise ValueError('Lua source too large')
    return source

def verify_lua_assets(resources):
    directory = Path(resources) / 'lua-vm'
    manifest = config_json(read_limited(directory / 'manifest.json', 16384))
    runtime = read_limited(directory / 'luau-web.js', 4 * 1024 * 1024)
    expected = '8bc7435d4818aad5ab0a2ad942730e574e8634d9b084ac834868610cc3623e24'
    if manifest.get('schema') != 1 or manifest.get('sha256') != expected or hashlib.sha256(runtime).hexdigest() != expected:
        raise ValueError('Invalid Luau runtime')
    runtime = runtime.decode('utf-8')
    if runtime.count('var getHeapMax=()=>2147483648') != 2:
        raise ValueError('Invalid Luau memory contract')
    worker = read_limited(directory / 'worker.js', 131072).decode('utf-8')
    bootstrap = read_limited(directory / 'bootstrap.luau', 262144).decode('utf-8')
    for name in ('LICENSE.Luau-Web.txt', 'LICENSE.Luau.txt'):
        if not read_limited(directory / name, 16384):
            raise ValueError('Luau license missing')
    return {'runtime': runtime, 'worker': worker, 'bootstrap': bootstrap}

def load_lua_assets():
    return verify_lua_assets(RESOURCES)

def render_html(settings=None, initial_page='flags'):
    html = (RESOURCES / 'ui.html').read_text(encoding='utf-8')
    initial_page = 'external' if initial_page == 'external' else 'flags'
    html = html.replace("window.syntaxInitialPage = 'flags';", 'window.syntaxInitialPage = ' + json.dumps(initial_page) + ';')
    settings = settings if isinstance(settings, dict) else {}
    theme = settings.get('theme') if settings.get('theme') in (*THEMES, 'custom') else 'purple'
    preferences = {'theme': theme, 'wallpaper': DEFAULT_WALLPAPER, 'wallpaper_tint': True, 'custom_color': '', 'menu_opacity': 1.0, 'potato': False, 'square_corners': False, 'offset_url': THEO_URL}
    preferences.update({key: value for key, value in settings.items() if key in ('theme', 'motion', 'snow', 'wallpaper', 'wallpaper_name', 'custom_color', 'menu_opacity', 'potato', 'square_corners')})
    if type(settings.get('wallpaper_tint')) is bool:
        preferences['wallpaper_tint'] = settings['wallpaper_tint']
    if settings.get('synenter') is True:
        preferences['synenter'] = True
    preset = builtin_wallpaper_name(preferences['wallpaper'])
    if preset:
        preferences['wallpaper_name'] = preset
    elif not preferences['wallpaper']:
        preferences['wallpaper_name'] = ''
    custom = {'color': '', 'accent': '', 'logoTheme': 'purple'}
    logo_theme = theme
    if theme == 'custom':
        color = normalize_color(settings.get('custom_color'))
        custom = {'color': color, 'accent': accent_color(color), 'logoTheme': nearest_theme(color)}
        logo_theme = custom['logoTheme']
        preferences['custom_color'] = color
    html = html.replace('window.syntaxPreferences = {};', 'window.syntaxPreferences = ' + json.dumps(preferences).replace('<', '\\u003c') + ';')
    html = html.replace('window.syntaxNative = false;', 'window.syntaxNative = true;')
    html = html.replace('window.syntaxCustom = {};', 'window.syntaxCustom = ' + json.dumps(custom) + ';')
    html = html.replace('window.syntaxLogoColors = {};', 'window.syntaxLogoColors = ' + json.dumps(LOGO_COLORS) + ';')
    if theme != 'purple':
        html = html.replace('<body class="starting">', '<body class="starting" data-theme="' + theme + '">')
    html = re.sub(r'(?<=Syntax )v[0-9.]+(?=</title>)', DISPLAY_VERSION, html)
    html = re.sub(r'>v[0-9.]+<', '>' + DISPLAY_VERSION + '<', html)
    html = html.replace("window.syntaxVersion = 'v2.1';", 'window.syntaxVersion = ' + json.dumps(DISPLAY_VERSION) + ';')
    html = html.replace('window.syntaxExternal = {};', 'window.syntaxExternal = ' + json.dumps({
        'settings': default_external_settings(), 'schema': [group for group in external_ui_schema() if group['tab'] != 'settings']}) + ';')
    icon = 'data:image/x-icon;base64,' + base64.b64encode((RESOURCES / 'syntax.ico').read_bytes()).decode('ascii')
    html = html.replace('src="syntax.ico"', f'src="{icon}"').replace('href="syntax.ico"', f'href="{icon}"')
    logos = theme_logos(RESOURCES)
    startup_logo = logos[logo_theme]
    if theme == 'custom':
        from PIL import Image
        image = theme_image('custom', RESOURCES, custom['color'])
        image.thumbnail((96, 96), Image.Resampling.LANCZOS)
        startup_logo = image_data_uri(image)
    html = re.sub(r'(<img class="startup-logo" src=")[^"]+', lambda match: match[1] + startup_logo, html)
    return html.replace('window.syntaxLogos = {};', 'window.syntaxLogos=' + json.dumps(logos) + ';')

def data_directory():
    if sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local')) / 'Syntax'
    return Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'Syntax'

WALLPAPER_LIMIT = 4 * 1024 * 1024
WALLPAPER_MAX_PIXELS = 24000000
WALLPAPER_SIZE = (2560, 1440)
WALLPAPER_CACHE_LIMIT = 16 * 1024 * 1024
WALLPAPER_CACHE_ENTRIES = 32
PREFERENCE_KEYS = ('rpc', 'motion', 'snow', 'potato', 'theme', 'tray', 'startup', 'offset_source', 'offset_url', 'LockF', 'auto_update', 'external_enabled', 'stream_proof', 'wallpaper', 'wallpaper_name', 'custom_color', 'menu_opacity', 'wallpaper_tint', 'square_corners')
SYNENTER_HASH = 'ce69920810de83d0459c669909f1108b0d476c63fc9edb1a9d505573c521959d'
WALLPAPER_NAME_RE = re.compile(r'[A-Za-z0-9 _-]{1,60}-[a-f0-9]{8}\.png\Z')
BUILTIN_WALLPAPER_NAMES = (
    ('builtin-nebula', 'Purple Nebula'),
    ('builtin-aurora', 'Lavender Aurora'),
    ('builtin-grid', 'Light Grid'),
    ('builtin-peaks', 'Purple Peaks'),
    ('builtin-bokeh', 'Soft Bokeh'),
)
DEFAULT_WALLPAPER, DEFAULT_WALLPAPER_NAME = 'builtin-grid', 'Light Grid'

@lru_cache(maxsize=1)
def builtin_wallpapers():
    from io import BytesIO
    from PIL import Image, ImageDraw
    items = []
    for index, (identifier, name) in enumerate(BUILTIN_WALLPAPER_NAMES):
        image = Image.new('RGB', (960, 540))
        draw = ImageDraw.Draw(image)
        for y in range(540):
            point = y / 539
            red = round((15 + index * 4) * (1 - point) + (86 + index * 8) * point)
            green = round((11 + index * 3) * (1 - point) + (47 + index * 6) * point)
            blue = round((25 + index * 7) * (1 - point) + (133 + index * 9) * point)
            draw.line((0, y, 959, y), fill=(red, green, blue))
        if index == 0:
            draw.ellipse((70, 40, 560, 510), fill=(94, 48, 143))
            draw.ellipse((390, 120, 900, 590), fill=(166, 105, 202))
            draw.ellipse((620, 30, 930, 280), fill=(204, 164, 226))
        elif index == 1:
            draw.polygon([(0, 470), (250, 150), (570, 430), (960, 180), (960, 540), (0, 540)], fill=(110, 62, 168))
            draw.polygon([(0, 520), (340, 290), (700, 500), (960, 330), (960, 540), (0, 540)], fill=(67, 38, 110))
            draw.line((0, 120, 960, 300), fill=(198, 150, 226), width=4)
        elif index == 2:
            for x in range(0, 960, 60):
                draw.line((x, 0, x, 540), fill=(122, 74, 160), width=1)
            for y in range(0, 540, 60):
                draw.line((0, y, 960, y), fill=(122, 74, 160), width=1)
            draw.ellipse((290, 90, 670, 470), outline=(205, 159, 230), width=6)
            draw.ellipse((390, 190, 570, 370), fill=(141, 91, 181))
        elif index == 3:
            draw.ellipse((720, 55, 860, 195), fill=(214, 188, 229))
            draw.polygon([(0, 520), (250, 210), (470, 500), (720, 160), (960, 460), (960, 540), (0, 540)], fill=(88, 48, 129))
            draw.polygon([(0, 540), (330, 330), (610, 540), (960, 360), (960, 540)], fill=(43, 27, 71))
        else:
            for x, y, radius in ((170, 130, 90), (450, 390, 120), (700, 190, 105), (860, 440, 130), (520, 120, 58)):
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(150, 108, 186))
            for x, y, radius in ((210, 160, 42), (480, 410, 55), (735, 220, 48), (890, 470, 60)):
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(224, 197, 238))
        buffer = BytesIO()
        image.save(buffer, format='JPEG', quality=76, optimize=True)
        items.append({'id': identifier, 'file': identifier, 'name': name, 'url': 'data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')})
    return tuple(items)

def builtin_wallpaper_name(identifier):
    return next((name for item, name in BUILTIN_WALLPAPER_NAMES if item == identifier), '')

_wallpaper_cache = OrderedDict()
_wallpaper_cache_lock = threading.RLock()

def wallpaper_directory(directory=None):
    return Path(directory if directory is not None else data_directory()) / 'wallpapers'

def normalize_color(value, default=THEME_COLORS['purple']):
    return value.lower() if isinstance(value, str) and re.fullmatch('#[0-9a-fA-F]{6}', value) else default

def color_channels(value):
    return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))

def nearest_theme(value):
    channels = color_channels(normalize_color(value))
    return min(LOGO_COLORS, key=lambda theme: sum((left - right) ** 2 for left, right in zip(channels, color_channels(LOGO_COLORS[theme]))))

def accent_color(value):
    import colorsys
    hue, lightness, saturation = colorsys.rgb_to_hls(*(channel / 255 for channel in color_channels(normalize_color(value))))
    lightness = min(.92, max(.22, lightness * 1.04))
    return '#' + ''.join(f'{round(channel * 255):02x}' for channel in colorsys.hls_to_rgb(hue, lightness, min(1.0, saturation * 1.22)))

def wallpaper_filename(name):
    stem = re.sub('[^A-Za-z0-9 _-]', '', Path(str(name)).stem[:40]).strip().replace(' ', '-') or 'wallpaper'
    return stem + '-' + uuid.uuid4().hex[:8] + '.png'

def wallpaper_display_name(name, filename=''):
    name = name.replace('\\', '/').rsplit('/', 1)[-1] if isinstance(name, str) else ''
    name = ''.join(character for character in name if character.isprintable()).strip()[:80]
    return name or filename.rsplit('-', 1)[0].replace('-', ' ')

def wallpaper_path(directory, filename):
    if not isinstance(filename, str) or not WALLPAPER_NAME_RE.fullmatch(filename):
        raise ValueError('Invalid wallpaper')
    directory = Path(directory)
    path = directory / filename
    if path.is_symlink() or path.resolve().parent != directory.resolve() or not path.is_file():
        raise ValueError('Wallpaper missing')
    if not 0 < path.stat().st_size <= WALLPAPER_LIMIT:
        raise ValueError('Image too large')
    return path

def wallpaper_files(directory, selected=''):
    import heapq
    result = []
    current = None
    for path in Path(directory).glob('*.png'):
        try:
            if not WALLPAPER_NAME_RE.fullmatch(path.name) or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
            if not 0 < stat.st_size <= WALLPAPER_LIMIT:
                continue
            item = (stat.st_mtime_ns, path.name, path)
            if len(result) < 12:
                heapq.heappush(result, item)
            elif item > result[0]:
                heapq.heapreplace(result, item)
            if path.name == selected:
                current = path
        except OSError:
            continue
    paths = [item[2] for item in heapq.nlargest(12, result)]
    if current is not None and current not in paths:
        paths = paths[:11] + [current]
    return paths

def wallpaper_image_check(image, formats):
    if image.format not in formats or min(image.size) < 1 or image.width * image.height > WALLPAPER_MAX_PIXELS:
        raise ValueError('Invalid image size')

def wallpaper_png(raw):
    from io import BytesIO
    from PIL import Image, ImageOps
    try:
        with Image.open(BytesIO(raw)) as image:
            wallpaper_image_check(image, ('PNG', 'JPEG', 'WEBP', 'BMP', 'GIF'))
            image.verify()
        with Image.open(BytesIO(raw)) as original:
            original.draft('RGB', WALLPAPER_SIZE)
            image = ImageOps.exif_transpose(original)
            image.thumbnail(WALLPAPER_SIZE, Image.Resampling.LANCZOS, reducing_gap=3.0)
            image = image.convert('RGB')
            image.info.clear()
            while True:
                output = BytesIO()
                image.save(output, format='PNG', compress_level=3)
                content = output.getvalue()
                if len(content) <= WALLPAPER_LIMIT:
                    return content
                if min(image.size) < 2:
                    raise ValueError('Image too large')
                image = image.resize((max(1, image.width * 3 // 4), max(1, image.height * 3 // 4)), Image.Resampling.LANCZOS)
    except (Image.DecompressionBombError, SyntaxError) as error:
        raise ValueError('Invalid image data') from error

def wallpaper_cache_clear(path):
    path = str(Path(path).resolve())
    with _wallpaper_cache_lock:
        for key in list(_wallpaper_cache):
            if key[0] == path:
                del _wallpaper_cache[key]

def wallpaper_uri(path, thumbnail=False):
    from io import BytesIO
    from PIL import Image
    path = wallpaper_path(Path(path).parent, Path(path).name)
    stat = path.stat()
    stamp = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    key = (str(path.resolve()), stamp, bool(thumbnail))
    with _wallpaper_cache_lock:
        for stale in list(_wallpaper_cache):
            if stale[0] == key[0] and stale[1] != stamp:
                del _wallpaper_cache[stale]
        verified = key in _wallpaper_cache
        if verified:
            _wallpaper_cache.move_to_end(key)
            if thumbnail:
                return _wallpaper_cache[key]
        raw = read_limited(path, WALLPAPER_LIMIT)
        if not verified:
            try:
                with Image.open(BytesIO(raw)) as image:
                    wallpaper_image_check(image, ('PNG',))
                    image.verify()
                with Image.open(BytesIO(raw)) as image:
                    image.load()
                    if thumbnail:
                        image.thumbnail((160, 90), Image.Resampling.LANCZOS, reducing_gap=3.0)
                        output = BytesIO()
                        image.convert('RGB').save(output, format='JPEG', quality=70)
                        raw = output.getvalue()
            except (Image.DecompressionBombError, SyntaxError) as error:
                raise ValueError('Invalid image data') from error
        stat = path.stat()
        if stamp != (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns):
            raise ValueError('Wallpaper changed')
        uri = ('data:image/jpeg;base64,' if thumbnail else 'data:image/png;base64,') + base64.b64encode(raw).decode('ascii')
        _wallpaper_cache[key] = uri if thumbnail else ''
        size = sum(len(value) for value in _wallpaper_cache.values())
        while len(_wallpaper_cache) > WALLPAPER_CACHE_ENTRIES or size > WALLPAPER_CACHE_LIMIT:
            _, value = _wallpaper_cache.popitem(last=False)
            size -= len(value)
        return uri

def normalize_menu_opacity(value):
    if type(value) not in (int, float) or not .5 <= value <= 1 or not math.isfinite(value):
        raise ValueError('Invalid window opacity')
    return round(float(value), 3)

class JsonObjectPairs(list):
    pass

def ensure_row_ids(rows):
    result, used = (copy.deepcopy(rows), set())
    for row in result:
        identifier = row.get('id', '')
        if not isinstance(identifier, str) or not re.fullmatch('[a-f0-9]{32}', identifier) or identifier in used:
            identifier = uuid.uuid4().hex
        row['id'] = identifier
        used.add(identifier)
        row.pop('missing', None)
        row.pop('duplicate', None)
    return result

def annotate_rows(rows, names):
    counts = Counter((row['suffix'] for row in rows))
    return [{**copy.deepcopy(row), 'duplicate': counts[row['suffix']] > 1, 'missing': None if names is None else row['suffix'] not in names} for row in rows]

def execution_rows(rows):
    counts = Counter((row['suffix'] for row in rows))
    return [copy.deepcopy(row) for row in rows if counts[row['suffix']] == 1]

def parse_flags(content):
    try:
        data = json.loads(content, object_pairs_hook=JsonObjectPairs)
    except RecursionError as error:
        raise ValueError('JSON nested too deeply') from error
    if isinstance(data, (dict, list)) and len(data) > MAX_FLAGS:
        raise ValueError(f'Maximum {MAX_FLAGS} FFlags')
    if isinstance(data, JsonObjectPairs):
        rows = [normalize_flag(name, value) for name, value in data]
    elif isinstance(data, dict):
        rows = [normalize_flag(name, value) for name, value in data.items()]
    elif isinstance(data, list):
        rows = []
        for entry in data:
            if isinstance(entry, JsonObjectPairs):
                entry = dict(entry)
            if not isinstance(entry, dict):
                raise ValueError('Invalid FFlag entry')
            name = entry.get('name') or str(entry.get('prefix', '')) + str(entry.get('suffix', ''))
            row = normalize_flag(name, entry.get('value'), entry.get('enabled', True), entry.get('source', 'raw'))
            if entry.get('needs_type'):
                row.update(type='unknown', needs_type=True, enabled=False)
            if 'prefix_pending_enabled' in entry:
                row['prefix_pending_enabled'] = bool(entry['prefix_pending_enabled'])
            row['id'] = entry.get('id', '')
            rows.append(row)
    else:
        raise ValueError('FFlag JSON required')
    if len(rows) > MAX_FLAGS:
        raise ValueError(f'Maximum {MAX_FLAGS} FFlags')
    return ensure_row_ids(rows)

def parse_flags_tolerant(content):
    """Parse all usable flags and report bad entries without aborting the import."""
    try:
        data = json.loads(content, object_pairs_hook=JsonObjectPairs)
    except RecursionError as error:
        raise ValueError('JSON nested too deeply') from error
    if isinstance(data, (dict, list)) and len(data) > MAX_FLAGS:
        raise ValueError(f'Maximum {MAX_FLAGS} FFlags')
    candidates = []
    if isinstance(data, JsonObjectPairs):
        candidates = [(name, value, True, 'raw', None) for name, value in data]
    elif isinstance(data, dict):
        candidates = [(name, value, True, 'raw', None) for name, value in data.items()]
    elif isinstance(data, list):
        for index, entry in enumerate(data, 1):
            if isinstance(entry, JsonObjectPairs):
                entry = dict(entry)
            if not isinstance(entry, dict):
                candidates.append((f'entry {index}', None, True, 'raw', 'Invalid FFlag entry'))
                continue
            name = entry.get('name') or str(entry.get('prefix', '')) + str(entry.get('suffix', ''))
            candidates.append((name, entry.get('value'), entry.get('enabled', True), entry.get('source', 'raw'), entry))
    else:
        raise ValueError('FFlag JSON required')
    rows, errors = [], []
    for name, value, enabled, source, entry in candidates:
        try:
            row = normalize_flag(name, value, enabled, source)
            if entry:
                if entry.get('needs_type'):
                    row.update(type='unknown', needs_type=True, enabled=False)
                if 'prefix_pending_enabled' in entry:
                    row['prefix_pending_enabled'] = bool(entry['prefix_pending_enabled'])
                row['id'] = entry.get('id', '')
            rows.append(row)
        except (TypeError, ValueError, OverflowError) as error:
            label = str(name).strip() or 'unnamed FFlag'
            errors.append(f'{label}: {error}')
    if not rows and errors:
        raise ValueError('No valid FFlags; ' + '; '.join(errors[:8]))
    return ensure_row_ids(rows), errors

def parse_text_flags(content):
    if not isinstance(content, str):
        raise ValueError('Invalid text file')
    rows = []
    for line_number, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(('#', '//', ';')):
            continue
        if '=' in line:
            name, value = line.split('=', 1)
        elif ':' in line:
            name, value = line.split(':', 1)
        else:
            raise ValueError(f'Line {line_number}: expected NAME=VALUE')
        name, value = name.strip(), value.strip()
        if not name or not NAME_RE.fullmatch(name):
            raise ValueError(f'Line {line_number}: invalid FFlag name')
        if value.lower() in ('true', 'false'):
            parsed = value.lower() == 'true'
        else:
            try:
                parsed = json.loads(value)
            except (json.JSONDecodeError, ValueError):
                parsed = value
        rows.append(normalize_flag(name, parsed))
        if len(rows) > MAX_FLAGS:
            raise ValueError(f'Maximum {MAX_FLAGS} FFlags')
    if not rows:
        raise ValueError('No FFlags found in the text file')
    return ensure_row_ids(rows)

def parse_text_flags_tolerant(content):
    if not isinstance(content, str):
        raise ValueError('Invalid text file')
    rows, errors = [], []
    for line_number, line in enumerate(content.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(('#', '//', ';')):
            continue
        current_name = ''
        try:
            if '=' in line:
                name, value = line.split('=', 1)
            elif ':' in line:
                name, value = line.split(':', 1)
            else:
                raise ValueError('expected NAME=VALUE')
            name, value = name.strip(), value.strip()
            current_name = name or 'unnamed FFlag'
            if not name or not NAME_RE.fullmatch(name):
                raise ValueError('invalid FFlag name')
            if value.lower() in ('true', 'false'):
                parsed = value.lower() == 'true'
            else:
                try:
                    parsed = json.loads(value)
                except (json.JSONDecodeError, ValueError):
                    parsed = value
            rows.append(normalize_flag(name, parsed))
        except (TypeError, ValueError, OverflowError) as error:
            errors.append(f'{current_name or "line " + str(line_number)}: {error}')
        if len(rows) >= MAX_FLAGS:
            break
    if not rows and errors:
        raise ValueError('No valid FFlags; ' + '; '.join(errors[:8]))
    if not rows:
        raise ValueError('No FFlags found in the text file')
    return ensure_row_ids(rows), errors

LEGACY_LOCKF_KEY = 'auto_apply'

class Settings:

    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / 'status.json'
        self.lock = threading.RLock()
        self.data = {'version': VERSION, 'f': [], 'rpc': True, 'motion': True, 'snow': True, 'potato': False, 'saved_presets': [], 'preset_overrides': {}, 'theme': 'purple', 'tray': True, 'startup': True, 'desktop_defaults': 1, 'offset_source': 'theo', 'offset_url': THEO_URL, 'LockF': True, 'auto_update': True, 'external_enabled': False, 'stream_proof': False, 'wallpaper': DEFAULT_WALLPAPER, 'wallpaper_name': DEFAULT_WALLPAPER_NAME, 'wallpaper_names': {}, 'wallpaper_tint': True, 'custom_color': '', 'menu_opacity': 1.0, 'square_corners': False}
        self.load_error = ''
        self._needs_save = True
        if self.path.exists():
            try:
                if self.path.stat().st_size > 16 * MAX_IMPORT_BYTES:
                    raise ValueError('Settings file too large')
                raw = config_json(read_limited(self.path, 16 * MAX_IMPORT_BYTES))
                if not isinstance(raw, dict):
                    raise ValueError('Invalid settings file')
                self.data['f'] = parse_flags(json.dumps(raw.get('f', [])))
                self.data['rpc'] = bool(raw.get('rpc', True))
                self.data['motion'] = bool(raw.get('motion', True))
                self.data['snow'] = bool(raw.get('snow', True))
                self.data['potato'] = bool(raw.get('potato', False))
                self.data['LockF'] = bool(raw.get('LockF', raw.get(LEGACY_LOCKF_KEY, True)))
                self.data['auto_update'] = bool(raw.get('auto_update', True))
                self.data['external_enabled'] = raw.get('external_enabled') is True
                if raw.get('synenter') is True:
                    self.data['synenter'] = True
                self.data['stream_proof'] = raw.get('stream_proof') is True
                if type(raw.get('wallpaper_tint')) is bool:
                    self.data['wallpaper_tint'] = raw['wallpaper_tint']
                if type(raw.get('square_corners')) is bool:
                    self.data['square_corners'] = raw['square_corners']
                if raw.get('desktop_defaults') == 1:
                    for key in ('tray', 'startup'):
                        self.data[key] = bool(raw.get(key, True))
                self.data['theme'] = raw.get('theme') if raw.get('theme') in (*THEMES, 'custom') else 'purple'
                self.data['offset_source'] = raw.get('offset_source') if raw.get('offset_source') in ('theo', 'local') else 'theo'
                try:
                    self.data['offset_url'] = normalize_offset_url(raw.get('offset_url', THEO_URL))
                except ValueError:
                    self.data['offset_url'] = THEO_URL
                wallpaper = raw.get('wallpaper', DEFAULT_WALLPAPER)
                if isinstance(wallpaper, str) and wallpaper.startswith('builtin-') and not builtin_wallpaper_name(wallpaper):
                    wallpaper = DEFAULT_WALLPAPER
                try:
                    self.data['wallpaper'] = wallpaper if builtin_wallpaper_name(wallpaper) else wallpaper_path(wallpaper_directory(self.directory), wallpaper).name if wallpaper else ''
                except (OSError, ValueError):
                    self.data['wallpaper'] = ''
                names = raw.get('wallpaper_names', {})
                if isinstance(names, dict):
                    self.data['wallpaper_names'] = {filename: wallpaper_display_name(name, filename) for filename, name in list(names.items())[-255:]
                        if isinstance(filename, str) and WALLPAPER_NAME_RE.fullmatch(filename) and isinstance(name, str)}
                if self.data['wallpaper']:
                    filename = self.data['wallpaper']
                    preset = builtin_wallpaper_name(filename)
                    self.data['wallpaper_name'] = preset if preset else wallpaper_display_name(self.data['wallpaper_names'].get(filename, raw.get('wallpaper_name')), filename)
                    if not preset:
                        self.data['wallpaper_names'][filename] = self.data['wallpaper_name']
                else:
                    self.data['wallpaper_name'] = ''
                self.data['custom_color'] = normalize_color(raw.get('custom_color'), '')
                opacity = raw.get('menu_opacity', 1.0)
                try:
                    self.data['menu_opacity'] = normalize_menu_opacity(opacity)
                except ValueError:
                    self.data['menu_opacity'] = 1.0
                saved = raw.get('saved_presets', [])
                for preset in saved[:100] if isinstance(saved, list) else []:
                    try:
                        self.data['saved_presets'].append({'id': str(preset['id']), 'name': str(preset['name'])[:60], 'rows': parse_flags(json.dumps(preset['rows']))})
                    except (ValueError, TypeError, KeyError):
                        continue
                overrides = raw.get('preset_overrides', {})
                for identifier, rows in list(overrides.items())[:100] if isinstance(overrides, dict) else []:
                    try:
                        self.data['preset_overrides'][identifier] = parse_flags(json.dumps(rows))
                    except (ValueError, TypeError):
                        continue
                self._needs_save = raw != self.data
            except (ValueError, OSError, TypeError, AttributeError) as error:
                self.load_error = str(error)
                try:
                    shutil.copy2(self.path, self.path.with_suffix('.corrupt-' + datetime.now().strftime('%Y%m%d-%H%M%S') + '.json'))
                except OSError:
                    pass

    def get(self, key):
        with self.lock:
            return copy.deepcopy(self.data[key])

    def unlocked(self):
        with self.lock:
            return self.data.get('synenter') is True

    def preferences(self):
        with self.lock:
            values = {key: copy.deepcopy(self.data[key]) for key in PREFERENCE_KEYS}
            if self.data.get('synenter') is True:
                values['synenter'] = True
            return values

    def set(self, key, value):
        self.set_many({key: value})

    def set_many(self, values):
        with self.lock:
            if 'wallpaper_tint' in values and type(values['wallpaper_tint']) is not bool:
                raise ValueError('Invalid wallpaper tint')
            if not self._needs_save and self.path.is_file() and all(self.data.get(key) == value for key, value in values.items()):
                return
            updated = copy.deepcopy(self.data)
            updated.update(copy.deepcopy(values))
            updated['version'] = VERSION
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.json.tmp')
            try:
                with temporary.open('w', encoding='utf-8') as stream:
                    # Keep settings ASCII so default Windows readers do not
                    # misdecode non-ASCII wallpaper names.
                    json.dump(updated, stream, ensure_ascii=True, indent=2, allow_nan=False)
                    stream.flush()
                    if stream.tell() > 16 * MAX_IMPORT_BYTES:
                        raise ValueError('Settings file too large')
                    os.fsync(stream.fileno())
                replace_shared_file(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
            self.data = updated
            self._needs_save = False
BUILTIN_PRESET_FILES = {'black-box': {'FIntCameraFarZPlane': {'value': '250', 'control': {'label': 'Black Box', 'type': 'dropdown', 'options': {'Near': '80', 'Medium': '250', 'Far': '500', 'Huge': '1000'}}}, 'otherdatainblackboxthingy': {'name': 'Black Box'}}, 'fps-boost': {'DFIntDebugDynamicRenderKiloPixels': {'value': '37', 'control': {'label': 'Render KiloPixels', 'type': 'dropdown', 'options': {'144p': '37', '240p': '77', '360p': '230', '480p': '410', '720p': '922'}}}, 'FIntCameraFarZPlane': {'value': '80', 'control': {'label': 'Camera Distance', 'type': 'dropdown', 'options': {'Near': '80', 'Medium': '250', 'Far': '500'}}}, 'preset': {'name': 'FPS Boost'}}, 'fps-max': {'RenderTextureTotalBudgetCount': {'value': '0', 'control': {'label': 'No Textures', 'type': 'button', 'value': '0'}}, 'TextureCompositorActiveJobs': {'value': '0', 'control': {'label': 'No Compositing', 'type': 'button', 'value': '0'}}, 'preset': {'name': 'FPS Max'}}, 'fps-performance': {'DFIntDebugDynamicRenderKiloPixels': {'value': '230', 'control': {'label': 'Render KiloPixels', 'type': 'dropdown', 'options': {'144p': '37', '240p': '77', '360p': '230', '480p': '410', '720p': '922'}}}, 'FRMFinalDistanceMaxStud': {'value': '250', 'control': {'label': 'Max Studs', 'type': 'integer'}}, 'preset': {'name': 'FPS Performance'}}, 'hitbox-sync': {'DFIntS2PhysicsSenderRate': {'value': '250', 'control': {'label': 'Hitbox Sync', 'type': 'integer'}}, 'preset': {'name': 'Hitbox Sync'}}, 'remove-textures': {'RenderTextureTotalBudgetCount': {'value': '0', 'control': {'label': 'Remove Textures', 'type': 'button', 'value': '0'}}, 'preset': {'name': 'Remove Textures'}}, 'resolution': {'DFIntDebugDynamicRenderKiloPixels': {'value': '922', 'control': {'label': 'Resolution', 'type': 'dropdown', 'options': {'144p': '37', '240p': '77', '360p': '230', '480p': '410', '720p': '922', '1080p': '2074'}}}, 'preset': {'name': 'Resolution'}}, 'scc': {'fos': {'flags': {'DFIntDebugDynamicRenderKiloPixels': '922', 'FIntCameraFarZPlane': '300', 'DFIntS2PhysicsSenderRate': '45'}, 'controls': {'DFIntDebugDynamicRenderKiloPixels': {'label': 'Resolution', 'type': 'dropdown', 'options': {'144p': '37', '240p': '77', '360p': '230', '480p': '410', '720p': '922', '1080p': '2074'}}}}, 'fps': {'flags': {'DFIntDebugDynamicRenderKiloPixels': '410', 'FIntCameraFarZPlane': '300', 'FRMFinalDistanceMaxStud': '250', 'DFIntS2PhysicsSenderRate': '45'}}, 'preset': {'name': 'Presets'}, 'quality': {'flags': {'DFIntDebugDynamicRenderKiloPixels': '2074', 'FIntDebugForceMSAASamples': '4', 'FIntDebugFRMOptionalMSAALevelOverride': '4', 'FIntCameraFarZPlane': '1000'}}}, 'sharpening': {'FIntDebugFRMOptionalMSAALevelOverride': {'value': '4'}, 'FIntDebugForceMSAASamples': {'value': '4', 'control': {'label': 'Sharpening', 'type': 'dropdown', 'options': {'1': '1', '2': '2', '4': '4', '8': '8'}, 'connects_to': 'FIntDebugFRMOptionalMSAALevelOverride'}}, 'preset': {'name': 'Sharpening'}}}

def load_presets():
    path = RESOURCES / 'configs' / 'presets.json'
    if path.exists():
        return json.loads(path.read_text(encoding='utf-8'))
    source = copy.deepcopy(BUILTIN_PRESET_FILES)
    items = []
    for identifier, files in source.items():
        item = {'id': identifier, 'name': identifier.replace('-', ' ').title(), 'flags': {}, 'controls': {}}
        for filename, value in files.items():
            name = filename[:-5] if filename.endswith('.json') else filename
            if isinstance(value, dict) and 'name' in value and ('value' not in value) and ('flags' not in value):
                item['name'] = str(value['name'])
                item['controls'].update(value.get('controls', {}))
            elif isinstance(value, dict) and 'value' in value:
                item['flags'][name] = value['value']
                if isinstance(value.get('control'), dict):
                    item['controls'][name] = value['control']
                item['controls'].update(value.get('controls', {}))
            elif isinstance(value, dict) and 'flags' in value:
                item['flags'].update(value['flags'])
                item['controls'].update(value.get('controls', {}))
            elif isinstance(value, dict):
                item['flags'].update({key: val for key, val in value.items() if not isinstance(val, (dict, list))})
            else:
                item['flags'][name] = value
        if item['flags']:
            items.append(item)
    return items

class Api:

    def __init__(self, directory=None, controller=None, catalog=None, background=False):
        global OFFSET_STORE
        self.settings = Settings(directory or data_directory())
        self.window = None
        self._ui_context = threading.local()
        self.lock = threading.RLock()
        self.logs = deque(maxlen=400)
        self.log_id = 0
        self.revision = 0
        self.rows = self.settings.get('f')
        self.prefixes = PrefixCatalog(RESOURCES, self.settings.directory)
        self.offset_store = OffsetStore(self.settings.directory, self.settings.get('offset_source'), url=self.settings.get('offset_url'))
        OFFSET_STORE = self.offset_store
        self.repository = RepositoryConfigs(RESOURCES, self.settings.directory)
        self._config_lock = threading.Lock()
        self.config_state = {'state': 'bundled', 'error': ''}
        self.community = []
        self.presets = []
        self.preset_revision = 0
        self._repository_snapshot = None
        snapshot = self.repository.load(self._validate_repository_file)
        try:
            self._install_repository(snapshot)
        except (ValueError, TypeError, KeyError):
            self._install_repository(self.repository.load_bundled(self._validate_repository_file))
        self.rows = self._resolve_prefixes(self.rows)
        self.catalog = catalog or OffsetCatalog(store=self.offset_store)
        self.flag_defaults = FlagDefaults(self.settings.directory)
        self.controller = controller or LockFController(self.log)
        self.controller.set_LockF(self.settings.get('LockF'))
        self.controller.set_flags(execution_rows(self.rows))
        self.update = {'state': 'unconfigured', 'current': VERSION, 'latest': '', 'url': '', 'error': ''}
        self._update_lock = threading.Lock()
        self._update_stop = threading.Event()
        self._update_notified = -math.inf
        self._installing_update = False
        self._auto_update_stop = threading.Event()
        self._auto_update_thread = None
        self._startup_checked = threading.Event()
        self._startup_thread = None
        self._catalog_thread = None
        self._offset_thread = None
        self._rpc_thread = None
        self._startup_failure_until = 0.0
        self._startup_services_lock = threading.Lock()
        self._services_started = False
        self._background = bool(background)
        self._startup_state = {'state': 'connecting', 'message': 'Loading...', 'completed': 1, 'total': 4, 'update_state': 'pending'}
        self._main_window_shown = False
        self._closing = False
        self._external_ack_token = ''
        self._external_ack_ready = 0.0
        self._rpc_stop = threading.Event()
        self._dump_cancel = threading.Event()
        self._dump_thread = None
        self._dump_state = {'state': 'idle', 'message': '', 'count': 0, 'path': ''}
        self.desktop = DesktopIntegration(self, RESOURCES)
        self.global_settings = GlobalSettingsStore()
        self.external = ExternalManager(self.settings.directory, Path(__file__), self.log)
        self.unlock_service = ExternalUnlockService(self)
        try:
            self.external.settings.update(stream_proof=self.settings.get('stream_proof'))
            enabled = self.external.initialize(self.settings.get('external_enabled'))
            if enabled != self.settings.get('external_enabled'):
                self.settings.set('external_enabled', enabled)
        except OSError:
            self.log('[!] External settings unavailable')
        self.window_active = True
        self._row_payload_key = None
        self._row_payload = []
        if self.settings.load_error:
            self.log('[!] Settings unavailable')
        self._consume_update_report()

    def _consume_update_report(self):
        path = self.settings.directory / 'updates' / 'result.json'
        try:
            report = config_json(read_limited(path, 4096))
            if isinstance(report, dict) and report.get('state') == 'done':
                self.log('[+] Update installed')
            elif isinstance(report, dict) and report.get('state') == 'error':
                self.log('[!] Update failed: ' + str(report.get('error', '')))
            path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass

    def log(self, message):
        import logging
        logging.getLogger('syntax').info(str(message)[:4096])
        with self.lock:
            self.log_id += 1
            self.logs.append({'id': self.log_id, 'time': datetime.now().strftime('%H:%M:%S'), 'text': str(message)[:4096]})

    @staticmethod
    def _validate_repository_file(name, data, *, is_presets=None):
        if is_presets is None:
            is_presets = name.endswith('/presets.json')
        if is_presets:
            if not isinstance(data, list) or len(data) > 100:
                raise ValueError('Invalid repository presets')
            identifiers = set()
            for item in data:
                if not isinstance(item, dict) or not isinstance(item.get('id'), str) or (not re.fullmatch('[a-z0-9-]{1,64}', item['id'])):
                    raise ValueError('Invalid preset identifier')
                if item['id'] in identifiers or not isinstance(item.get('name'), str) or len(item['name']) > 80:
                    raise ValueError('Invalid preset name')
                if not item['name'].strip():
                    raise ValueError('Invalid preset name')
                item['name'].encode('utf-8')
                identifiers.add(item['id'])
                if not isinstance(item.get('flags'), dict) or not isinstance(item.get('controls', {}), dict):
                    raise ValueError('Invalid preset flags')
                parse_flags(json.dumps(item['flags']))
                for key, control in item.get('controls', {}).items():
                    if key not in item['flags']:
                        raise ValueError('Control flag missing')
                    if not isinstance(control, dict) or control.get('type') not in ('dropdown', 'integer', 'button'):
                        raise ValueError('Invalid preset control')
                    label = control.get('label', key)
                    if not isinstance(label, str) or len(label) > 160:
                        raise ValueError('Invalid control label')
                    label.encode('utf-8')
                    options = control.get('options', {})
                    if not isinstance(options, dict) or len(options) > 100:
                        raise ValueError('Invalid preset options')
                    if control['type'] == 'dropdown' and (not options):
                        raise ValueError('Empty preset options')
                    for option, value in options.items():
                        if not isinstance(option, str) or len(option) > 80:
                            raise ValueError('Invalid option label')
                        option.encode('utf-8')
                        normalize_flag(key, value)
                    if 'value' in control:
                        normalize_flag(key, control['value'])
                    linked = control.get('connects_to')
                    if linked is not None and (not isinstance(linked, str) or linked not in item['flags']):
                        raise ValueError('Linked control flag missing')
        else:
            if not isinstance(data, dict):
                raise ValueError('Invalid community pack')
            parse_flags(json.dumps(data))

    def _resolve_prefixes(self, rows):
        resolved = copy.deepcopy(rows)
        mapping = self.prefixes.mapping
        for row in resolved:
            if row['prefix']:
                expected = mapping.get(row['suffix'])
                if expected and flag_type(expected + row['suffix'], row['value']) != flag_type(row['name'], row['value']):
                    row.setdefault('prefix_pending_enabled', row['enabled'])
                    row.update(type='unknown', needs_type=True, enabled=False)
                continue
            prefix = mapping.get(row['suffix'])
            if prefix:
                row.update(normalize_flag(prefix + row['suffix'], row['value'], row.pop('prefix_pending_enabled', row['enabled']), row['source']))
                row.pop('needs_type', None)
            else:
                row.setdefault('prefix_pending_enabled', row['enabled'])
                row.update(type='unknown', needs_type=True, enabled=False)
        return resolved

    def _install_repository(self, snapshot):
        if snapshot == self._repository_snapshot:
            return False
        manifest, files = (snapshot['manifest'], snapshot['files'])
        overrides = self.settings.get('preset_overrides')
        presets = []
        for item in files[manifest['presets']]:
            item = {key: copy.deepcopy(item[key]) for key in ('id', 'name', 'flags', 'controls') if key in item}
            item['controls'] = item.get('controls', {})
            item['rows'] = self._resolve_prefixes(overrides[item['id']] if item['id'] in overrides else parse_flags(json.dumps(item['flags'])))
            item['builtin'] = True
            presets.append(item)
        presets.extend(({**preset, 'builtin': False, 'flags': {row['name']: row['value'] for row in preset['rows']}, 'controls': {}, 'rows': self._resolve_prefixes(preset['rows'])} for preset in self.settings.get('saved_presets')))
        community = [{**pack, 'rows': self._resolve_prefixes(parse_flags(json.dumps(files[pack['file']])))} for pack in manifest['packs']]
        with self.lock:
            self.presets = presets
            self.community = community
            self.preset_revision += 1
            self._repository_snapshot = copy.deepcopy(snapshot)
        return True

    def refresh_configs(self):
        if self._closing or not self._config_lock.acquire(blocking=False):
            return {'ok': True, 'busy': True}
        with self.lock:
            self.config_state = {'state': 'loading', 'error': ''}

        def worker():
            try:
                snapshot = self.repository.refresh(self._validate_repository_file)
                if not self._closing:
                    self._install_repository(snapshot)
                    with self.lock:
                        self.config_state = {'state': 'github', 'error': ''}
                    self.log('[+] Repository configs updated')
            except Exception as error:
                with self.lock:
                    self.config_state = {'state': 'offline', 'error': str(error)}
                self.log('[i] Using local repository configs')
            finally:
                self._config_lock.release()
        threading.Thread(target=worker, name='syntax-configs', daemon=True).start()
        return {'ok': True}

    def get_community(self):
        with self.lock:
            return {'ok': True, 'items': [{**copy.deepcopy(pack), 'rows': annotate_rows(pack['rows'], self.catalog.known_names)} for pack in self.community], 'revision': self.preset_revision, 'catalog_revision': self.catalog.revision, 'source': copy.deepcopy(self.config_state)}

    def apply_community(self, identifier):
        with self.lock:
            pack = next((pack for pack in self.community if pack['id'] == identifier), None)
            if pack is None:
                return {'ok': False, 'error': 'Pack not found'}
            try:
                additions = self._resolve_prefixes(pack['rows'])
                replaced = {row['suffix'] for row in additions}
                result = self._commit([row for row in self.rows if row['suffix'] not in replaced] + additions)
                self.log('[+] Community pack: ' + pack['name'])
                return result
            except (OSError, ValueError) as error:
                return {'ok': False, 'error': str(error)}

    def add_prefixes(self):
        try:
            try:
                self.prefixes.refresh(force=True)
            except (requests.RequestException, ValueError, OSError) as error:
                self.log(f'[i] Cached prefixes: {error}')
            with self.lock:
                resolved = self._resolve_prefixes(self.rows)
                changed = sum((old['name'] != new['name'] for old, new in zip(self.rows, resolved)))
                result = self._commit(resolved)
                for item in self.presets + self.community:
                    item['rows'] = self._resolve_prefixes(item['rows'])
                self.preset_revision += 1
                return {**result, 'changed': changed, 'unresolved': sum((not row['prefix'] for row in resolved))}
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': str(error)}

    def start(self):
        with self.lock:
            if self._startup_thread is not None or self._closing:
                return
            self._startup_thread = threading.Thread(target=self._run_startup, name='syntax-startup', daemon=True)
        self._startup_thread.start()

    def _set_startup(self, state, message, completed):
        with self.lock:
            if self._closing or self._services_started and state not in ('finishing', 'ready'):
                return
            self._startup_state.update(state=state, message=message, completed=completed)

    def _run_startup(self):
        if self._closing:
            return
        self._start_services()
        if self._closing:
            return
        try:
            self.check_updates()
        except Exception as error:
            self.log('[i] Update check: ' + error_message(error))

    def _start_services(self):
        with self._startup_services_lock:
            if self._services_started or self._closing:
                return
            if self.update.get('state') in ('downloading', 'preparing', 'restarting'):
                self._set_startup('update_available', 'Updating Syntax...', 3)
                return
            self._services_started = True
            self._startup_failure_until = 0.0
            self._set_startup('finishing', 'Starting services...', 3)
            try:
                self._initialize_desktop()
            except Exception as error:
                self.log('[!] Desktop setup: ' + error_message(error))
            starters = (self.controller.start,
                        self._start_catalog,
                        self._start_rpc,
                        self._start_auto_updates,
                        self.external.start_if_enabled,
                        self.refresh_configs)
            for starter in starters:
                if self._closing:
                    return
                try:
                    starter()
                except Exception as error:
                    self.log('[!] Startup service: ' + error_message(error))
            self._set_startup('ready', 'Ready', 4)

    def complete_startup(self):
        if self._closing:
            return {'ok': False, 'error': 'Application is closing'}
        if self.update.get('state') in ('downloading', 'preparing', 'restarting'):
            return {'ok': False, 'error': 'Update in progress'}
        self._start_services()
        return {'ok': True}

    def show_main_window(self):
        with self.lock:
            if self._closing or self._startup_state['state'] != 'ready':
                return {'ok': False, 'error': 'Application is not ready'}
            if self._main_window_shown:
                return {'ok': True}
            if self.window is None:
                return {'ok': False, 'error': 'Window is unavailable'}
            resizing = False
            try:
                result = self.apply_menu_opacity()
                if not result['ok']:
                    raise RuntimeError(result['error'])
                resizing = True
                set_window_layout(self.window, main=True)
                result = self.apply_menu_opacity()
                if not result['ok']:
                    raise RuntimeError(result['error'])
                self._main_window_shown = True
                return {'ok': True}
            except Exception as error:
                if resizing:
                    try:
                        set_window_layout(self.window)
                    except Exception as rollback_error:
                        self.log('[!] Window restore: ' + error_message(rollback_error))
                self.log('[!] Window setup: ' + error_message(error))
                return {'ok': False, 'error': 'Window setup failed'}

    def _initialize_desktop(self):
        self.desktop.start()
        if sys.platform != 'win32':
            return
        values = {}
        try:
            if self.settings.get('startup'):
                set_startup(True, Path(__file__))
        except (OSError, ValueError, RuntimeError) as error:
            values['startup'] = False
            self.log(f'[!] Startup failed: {error}')
        try:
            self.settings.set_many(values)
        except (OSError, ValueError) as error:
            self.log(f'[!] Preferences save failed: {error}')

    def _prefetch_catalog(self):
        try:
            self.prefixes.refresh()
            with self.lock:
                if self._closing:
                    return
                resolved = self._resolve_prefixes(self.rows)
                if resolved != self.rows:
                    self._commit(resolved)
                for item in self.presets + self.community:
                    item['rows'] = self._resolve_prefixes(item['rows'])
                self.preset_revision += 1
        except Exception as error:
            if not self._closing:
                self.log(f'[i] Prefix catalog offline: {error}')

    def _start_catalog(self):
        with self.lock:
            if self._catalog_thread is not None or self._closing or not self._services_started:
                return
            self._catalog_thread = threading.Thread(target=self._prefetch_catalog, name='syntax-catalog', daemon=True)
            self._catalog_thread.start()
            self._offset_thread = threading.Thread(target=self._resolve_offsets, name='syntax-offsets', daemon=True)
            self._offset_thread.start()

    def _resolve_offsets(self):
        while not self._closing and not self.offset_store.cancel.is_set():
            try:
                self.catalog.refresh()
            except (OSError, ValueError, RuntimeError, requests.RequestException):
                pass
            if self.offset_store.cancel.wait(2):
                break

    def _start_rpc(self):
        with self.lock:
            if self._rpc_thread is not None or self._closing or not self.settings.get('rpc'):
                return
            self._rpc_thread = threading.Thread(target=self._rpc_loop, name='syntax-rpc', daemon=True)
            self._rpc_thread.start()

    def shutdown(self):
        if self._closing:
            return
        self._closing = True
        self._rpc_stop.set()
        self._update_stop.set()
        self._auto_update_stop.set()
        self._startup_checked.set()
        self._dump_cancel.set()
        self.repository.cancel.set()
        self.offset_store.cancel.set()
        self.prefixes.cancel.set()
        self.unlock_service.shutdown()
        self.flag_defaults.cancel.set()
        self.external.shutdown()
        self.desktop.stop()
        for worker in (self._startup_thread, self._catalog_thread, self._offset_thread, self._rpc_thread):
            if worker and worker is not threading.current_thread():
                worker.join(timeout=1)
        if self._auto_update_thread and self._auto_update_thread is not threading.current_thread():
            self._auto_update_thread.join(timeout=3)
        if self._dump_thread and self._dump_thread is not threading.current_thread():
            self._dump_thread.join(timeout=3)
        if not self.controller.close():
            self.log('[!] Memory shutdown timed out')
        self.offset_store.close()

    def _rpc_loop(self):
        presence = None
        try:
            while not self._rpc_stop.is_set():
                if self.settings.get('rpc'):
                    try:
                        if presence is None:
                            from pypresence import Presence
                            presence = Presence(DISCORD_APP_ID)
                            presence.connect()
                        active = sys.platform == 'win32' and bool(find_roblox_processes())
                        state = 'Injecting FFlags with Syntax' if active else 'chilling :>'
                        presence.update(details='Syntax ' + DISPLAY_VERSION, state=state, large_image='syntax',
                                        buttons=[{'label': 'Discord Server', 'url': DISCORD_URL},
                                                 {'label': 'Github Page', 'url': f'https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}'}])
                    except Exception:
                        if presence:
                            try:
                                presence.close()
                            except Exception:
                                pass
                        presence = None
                elif presence:
                    try:
                        presence.close()
                    except Exception:
                        pass
                    presence = None
                self._rpc_stop.wait(15)
        finally:
            if presence:
                try:
                    presence.close()
                except Exception:
                    pass

    @staticmethod
    def auto_update_supported():
        return sys.platform == 'win32' and bool(getattr(sys, 'frozen', False))

    def _auto_update_once(self):
        if self._closing or not self.settings.get('auto_update') or not self.auto_update_supported():
            return {'ok': True, 'skipped': True}
        result = self.check_updates()
        if not result.get('ok') or result.get('busy'):
            return result
        if not self._startup_checked.wait(20):
            return {'ok': False, 'error': 'Update check timed out'}
        if self._closing or not self.settings.get('auto_update'):
            return {'ok': True, 'skipped': True}
        with self.lock:
            available = self.update.get('state') == 'available'
        return self.install_update() if available else {'ok': True}

    def _auto_update_loop(self):
        while not self._auto_update_stop.wait(AUTO_UPDATE_INTERVAL):
            try:
                self._auto_update_once()
            except Exception as error:
                self.log('[!] Auto-update failed: ' + error_message(error))

    def _start_auto_updates(self):
        with self.lock:
            if self._auto_update_thread is None and not self._closing and self.settings.get('auto_update') and self.auto_update_supported():
                self._auto_update_thread = threading.Thread(target=self._auto_update_loop, name='syntax-auto-update', daemon=True)
                self._auto_update_thread.start()

    def _commit(self, rows):
        if len(rows) > MAX_FLAGS:
            raise ValueError(f'Maximum {MAX_FLAGS} FFlags')
        rows = ensure_row_ids(rows)
        rows = self._resolve_prefixes(rows)
        if rows == self.rows:
            return {'ok': True, 'count': len(rows)}
        self.settings.set('f', rows)
        self.rows = copy.deepcopy(rows)
        self.revision += 1
        self.controller.set_flags(execution_rows(rows))
        return {'ok': True, 'count': len(rows)}

    def get_state(self, after=0, after_revision=-1, after_catalog=-1, after_status=-1):
        external = self.external.status()
        with self.lock:
            state = self.controller.snapshot(int(after_status))
            key = (self.revision, self.catalog.revision)
            rows = None
            if int(after_revision) != self.revision or int(after_catalog) != self.catalog.revision:
                if key != self._row_payload_key:
                    self._row_payload = annotate_rows(self.rows, self.catalog.known_names)
                    self._row_payload_key = key
                rows = self._row_payload
            settings = self.settings.preferences()
            settings['external_enabled'] = external['enabled']
            custom = {'color': '', 'accent': '', 'logoTheme': 'purple'}
            if settings.get('theme') == 'custom':
                color = normalize_color(settings.get('custom_color'))
                custom = {'color': color, 'accent': accent_color(color), 'logoTheme': nearest_theme(color)}
            startup = {**self._startup_state, 'remaining': max(0, math.ceil(self._startup_failure_until - time.monotonic()))}
            return {'ok': True, 'version': DISPLAY_VERSION, 'revision': self.revision, 'rows': rows, 'status': state, 'catalog_revision': self.catalog.revision, 'preset_revision': self.preset_revision, 'logs': [entry for entry in self.logs if entry['id'] > int(after)], 'update': copy.deepcopy(self.update), 'startup': startup, 'settings': settings, 'capabilities': {'auto_update': self.auto_update_supported(), 'external': self.external.supported()}, 'external': external, 'dump': copy.deepcopy(self._dump_state), 'offsets': self.offset_store.snapshot(), 'configs': copy.deepcopy(self.config_state), 'window_active': self.window_active, 'custom': custom}

    def apply_flags(self):
        try:
            with self.lock:
                if self._closing:
                    raise RuntimeError('Application is closing')
                self.controller.set_flags(execution_rows(self.rows))
                self.controller.request_apply()
            return {'ok': True, 'queued': True}
        except (ValueError, RuntimeError) as error:
            return {'ok': False, 'error': str(error)}

    def uninject_flags(self):
        try:
            with self.lock:
                if self._closing:
                    raise RuntimeError('Application is closing')
                self.controller.request_uninject()
            return {'ok': True, 'queued': True}
        except (ValueError, RuntimeError) as error:
            return {'ok': False, 'error': str(error)}

    def add_flag(self, name, value):
        try:
            row = normalize_flag(name, value)
            with self.lock:
                rows = copy.deepcopy(self.rows)
                rows.append(row)
                return self._commit(rows)
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': flag_error_message(name, error)}

    def edit_flag(self, name, value):
        try:
            with self.lock:
                rows = copy.deepcopy(self.rows)
                row = next((r for r in rows if r['id'] == name or r['name'] == name), None)
                if row is None:
                    raise ValueError('FFlag not found')
                row.update(normalize_flag(row['name'], value, row['enabled'], row['source']))
                return self._commit(rows)
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': flag_error_message(name, error)}

    def toggle_flag(self, name, enabled):
        try:
            with self.lock:
                rows = copy.deepcopy(self.rows)
                row = next((r for r in rows if r['id'] == name or r['name'] == name), None)
                if row is None:
                    raise ValueError('FFlag not found')
                if enabled and row.get('needs_type'):
                    raise ValueError('Choose FFlag type')
                row['enabled'] = bool(enabled)
                return self._commit(rows)
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': flag_error_message(name, error)}

    def delete_flag(self, name):
        try:
            with self.lock:
                target = next((row for row in self.rows if row['id'] == name or row['name'] == name), None)
                return self._commit([row for row in self.rows if row is not target])
        except OSError as error:
            return {'ok': False, 'error': error_message(error)}

    def clear_flags(self):
        try:
            with self.lock:
                return self._commit([])
        except OSError as error:
            return {'ok': False, 'error': error_message(error)}

    def set_raw_flags(self, content):
        try:
            if len(content.encode('utf-8')) > MAX_IMPORT_BYTES:
                raise ValueError('JSON too large')
            rows, skipped = parse_flags_tolerant(content)
            with self.lock:
                result = self._commit(rows)
                if skipped:
                    result['warning'] = 'Skipped: ' + '; '.join(skipped[:8])
                    result['skipped'] = len(skipped)
                return result
        except (ValueError, TypeError, OSError) as error:
            return {'ok': False, 'error': error_message(error)}

    def get_raw_flags(self):
        with self.lock:
            records = len({row['suffix'] for row in self.rows}) < len(self.rows) or any((row.get('needs_type') or not row['enabled'] for row in self.rows))
            data = copy.deepcopy(self.rows) if records else {row['name']: row['value'] for row in self.rows}
            return {'ok': True, 'content': json.dumps(data, indent=2)}

    def _dialog(self, save=False, multiple=True, allow_text=False):
        window = self._ui_window()
        if window is None:
            return None
        import webview
        if save:
            paths = window.create_file_dialog(webview.FileDialog.SAVE, save_filename='Syntax_Flags.json', file_types=('JSON (*.json)',))
        else:
            file_types = ('JSON (*.json)', 'Text (*.txt)') if allow_text else ('JSON (*.json)',)
            paths = window.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=multiple, file_types=file_types)
        if not paths:
            return None
        if save:
            return paths[0] if isinstance(paths, (list, tuple)) else paths
        return list(paths) if isinstance(paths, (list, tuple)) else [paths]

    def import_flag_documents(self, documents):
        try:
            documents = normalize_documents(documents, MAX_IMPORT_BYTES)
            merged = []
            skipped = []
            for document in documents:
                content = document['content']
                if document['name'].lower().endswith('.txt'):
                    try:
                        rows, errors = parse_flags_tolerant(content)
                    except ValueError:
                        rows, errors = parse_text_flags_tolerant(content)
                else:
                    rows, errors = parse_flags_tolerant(content)
                merged.extend(rows)
                skipped.extend(errors)
                if len(merged) > MAX_FLAGS:
                    raise ValueError(f'Maximum {MAX_FLAGS} FFlags')
            with self.lock:
                result = self._commit(merged)
                if skipped:
                    result['warning'] = 'Skipped: ' + '; '.join(skipped[:8])
                    result['skipped'] = len(skipped)
                return result
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def load_flags(self):
        try:
            paths = self._dialog(allow_text=True)
            if not paths:
                return {'ok': False, 'cancelled': True}
            documents = []
            total = 0
            for value in paths:
                path = Path(value)
                content = read_limited(path, MAX_IMPORT_BYTES)
                total += len(content)
                if total > MAX_IMPORT_BYTES:
                    raise ValueError('Import files too large')
                documents.append({'name': path.name, 'content': content.decode('utf-8-sig')})
            return self.import_flag_documents(documents)
        except (OSError, UnicodeError, ValueError) as error:
            return {'ok': False, 'error': error_message(error)}

    def load_preset_json(self):
        try:
            paths = self._dialog(multiple=False)
            if not paths:
                return {'ok': False, 'cancelled': True}
            path = Path(paths[0])
            if path.suffix.lower() != '.json':
                raise ValueError('JSON file required for preset import')
            content = read_limited(path, MAX_IMPORT_BYTES).decode('utf-8-sig')
            document = normalize_documents([{'name': path.name, 'content': content}], MAX_IMPORT_BYTES)[0]
            result = self.inspect_flags(document['content'])
            return {**result, 'content': document['content'], 'name': document['name']} if result['ok'] else result
        except (OSError, UnicodeError, ValueError) as error:
            return {'ok': False, 'error': error_message(error)}

    def export_flags(self):
        try:
            path = self._dialog(save=True)
            if not path:
                return {'ok': False, 'cancelled': True}
            Path(path).write_text(self.get_raw_flags()['content'] + '\n', encoding='utf-8')
            return {'ok': True}
        except OSError as error:
            return {'ok': False, 'error': error_message(error)}

    def get_presets(self):
        with self.lock:
            items = []
            for preset in self.presets:
                rows = annotate_rows(preset['rows'], self.catalog.known_names)
                items.append({**copy.deepcopy(preset), 'rows': rows, 'flags': {row['name']: row['value'] for row in rows}, 'controls': self._preset_controls(preset, rows), 'missing': sum((row['missing'] is True for row in rows)), 'duplicates': sum((row['duplicate'] for row in rows))})
            return {'ok': True, 'items': items, 'revision': self.preset_revision, 'catalog_revision': self.catalog.revision}

    @staticmethod
    def _preset_controls(preset, rows):
        names = {row['suffix']: row['name'] for row in rows}
        controls = {}
        for name, control in preset.get('controls', {}).items():
            full = names.get(source_clean_name(name))
            if full is None:
                continue
            control = copy.deepcopy(control)
            linked = control.get('connects_to')
            if linked:
                target = names.get(source_clean_name(linked))
                if target:
                    control['connects_to'] = target
                else:
                    control.pop('connects_to')
            controls[full] = control
        return controls

    def inspect_flags(self, content):
        try:
            if len(content.encode('utf-8')) > MAX_IMPORT_BYTES:
                raise ValueError('JSON too large')
            rows = parse_flags(content)
            return {'ok': True, 'rows': annotate_rows(rows, self.catalog.known_names), 'source_available': self.catalog.known_names is not None}
        except (ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def save_preset(self, name, content):
        try:
            name = str(name).strip()
            if not name or len(name) > 60:
                raise ValueError('Preset name required')
            result = self.inspect_flags(content)
            if not result['ok']:
                return result
            rows = ensure_row_ids(result['rows'])
            if not rows:
                raise ValueError('Add FFlags first')
            with self.lock:
                saved = self.settings.get('saved_presets')
                if len(saved) >= 100:
                    raise ValueError('Maximum 100 presets')
                item = {'id': 'saved-' + uuid.uuid4().hex, 'name': name, 'rows': rows}
                self.settings.set('saved_presets', saved + [item])
                self.presets.append({**copy.deepcopy(item), 'builtin': False, 'controls': {}, 'flags': {row['name']: row['value'] for row in rows}})
                self.preset_revision += 1
                return {'ok': True, 'id': item['id'], 'count': len(rows)}
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': error_message(error)}

    def debloat_flags(self):
        try:
            self.catalog.refresh()
            names = self.catalog.known_names
            with self.lock:
                kept = [row for row in self.rows if row['suffix'] in names]
                removed = len(self.rows) - len(kept)
                return {**self._commit(kept), 'removed': removed}
        except Exception:
            return {'ok': False, 'error': 'Debloat failed'}

    def debloat_draft(self, content):
        try:
            result = self.inspect_flags(content)
            if not result['ok']:
                return result
            self.catalog.refresh()
            names = self.catalog.known_names
            kept = [row for row in result['rows'] if row['suffix'] in names]
            return {'ok': True, 'rows': annotate_rows(kept, names), 'removed': len(result['rows']) - len(kept)}
        except Exception:
            return {'ok': False, 'error': 'Debloat failed'}

    def debloat_presets(self, identifier=''):
        try:
            self.catalog.refresh()
            names = self.catalog.known_names
            with self.lock:
                presets = copy.deepcopy(self.presets)
                targets = [preset for preset in presets if preset['id'] == identifier] if identifier else [preset for preset in presets if not preset['builtin']]
                if identifier and (not targets):
                    raise ValueError('Preset not found')
                removed = 0
                for preset in targets:
                    kept = [row for row in preset['rows'] if row['suffix'] in names]
                    removed += len(preset['rows']) - len(kept)
                    preset['rows'] = kept
                    preset['flags'] = {row['name']: row['value'] for row in kept}
                overrides = {preset['id']: preset['rows'] for preset in presets if preset['builtin']}
                saved = [{key: preset[key] for key in ('id', 'name', 'rows')} for preset in presets if not preset['builtin']]
                self.settings.set_many({'saved_presets': saved, 'preset_overrides': overrides} if identifier else {'saved_presets': saved})
                self.presets = presets
                self.preset_revision += 1
                return {'ok': True, 'removed': removed}
        except Exception as error:
            return {'ok': False, 'error': error_message(error)}

    def apply_preset(self, identifier, overrides=None):
        try:
            item = next((p for p in self.presets if p['id'] == identifier), None)
            if item is None:
                raise ValueError('Preset not found')
            additions = copy.deepcopy(item['rows'])
            controls = self._preset_controls(item, additions)
            values = {row['name']: row['value'] for row in additions}
            changed_names = set()
            for name, value in (overrides or {}).items():
                if name in values:
                    values[name] = value
                    changed_names.add(name)
                    linked = controls.get(name, {}).get('connects_to')
                    if linked:
                        values[linked] = value
                        changed_names.add(linked)
            for row in additions:
                if row['name'] in changed_names:
                    row['value'] = str(values[row['name']])
                if not row.get('needs_type'):
                    row.update(normalize_flag(row['name'], row['value'], row['enabled'], 'preset'))
                row['id'] = uuid.uuid4().hex
            with self.lock:
                replaced = {row['suffix'] for row in additions}
                rows = [row for row in self.rows if row['suffix'] not in replaced] + additions
                result = self._commit(rows)
            self.log('[+] ' + item['name'])
            return result
        except (ValueError, TypeError, OSError) as error:
            return {'ok': False, 'error': error_message(error)}

    def validate_flags(self):
        try:
            self.catalog.refresh()
            available = self.catalog.known_names
            with self.lock:
                missing = [row['name'] for row in self.rows if row['suffix'] not in available]
            return {'ok': True, 'missing': missing, 'count': len(available)}
        except Exception as error:
            return {'ok': False, 'error': error_message(error)}

    def sync_offsets(self):
        try:
            entries = self.catalog.entries(force=True)
            self.controller.refresh()
            return {'ok': True, 'count': len(entries), 'version': self.catalog.version, 'temporary': True}
        except Exception as error:
            return {'ok': False, 'error': str(error)[:240] or 'Offsets unavailable'}

    def select_offset_source(self, source):
        previous = self.offset_store.source
        try:
            self.offset_store.set_source(source)
            if source == 'local':
                self.offset_store.document()
            self.settings.set('offset_source', source)
            self.catalog._at = 0
            self.catalog.known_names = None
            self.controller.refresh()
            self.catalog.revision += 1
            return {'ok': True}
        except (ValueError, OSError) as error:
            self.offset_store.set_source(previous)
            return {'ok': False, 'error': str(error)}

    def set_offset_url(self, url):
        try:
            url = normalize_offset_url(url) if str(url).strip() else THEO_URL
            self.offset_store.set_url(url)
            self.settings.set('offset_url', url)
            self.catalog._at = 0
            self.catalog.known_names = None
            self.controller.refresh()
            self.catalog.revision += 1
            return {'ok': True, 'url': url}
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': str(error)}

    def dump_offsets(self):
        if sys.platform != 'win32':
            return {'ok': False, 'error': 'Windows required'}
        with self.lock:
            if self._dump_thread and self._dump_thread.is_alive():
                return {'ok': True, 'busy': True}
            self._dump_cancel.clear()
            self._dump_state = {'state': 'running', 'message': 'Locating Roblox', 'count': 0, 'path': ''}

            def progress(message):
                with self.lock:
                    self._dump_state['message'] = message

            def worker():
                process = None
                try:
                    with self.offset_store._lock, self.offset_store._dump_lock:
                        if self._closing or self._dump_cancel.is_set():
                            raise RuntimeError('Dump cancelled')
                        pids = find_roblox_processes()
                        if not pids:
                            raise ValueError('Start Roblox first')
                        process = AdvancedInjector(pids[0], self.log, read_only=True)
                        hints = self.offset_store._cached.get(process.identity.get('version', ''), {}).get('layout', {})
                        dumper = EDumper(process, self._dump_cancel, progress)
                        document = dumper.dump(hints)
                        path = self.offset_store.save_dump(document)
                    with self.lock:
                        self._dump_state = {'state': 'done', 'message': 'Offsets saved', 'count': len(document['flags']), 'path': path}
                    self.log(f"[+] Dumped {len(document['flags'])} offsets: {path}")
                    if self.offset_store.source == 'local':
                        with self.lock:
                            self.catalog._at = 0
                            self.catalog.known_names = None
                            self.catalog.revision += 1
                        self.controller.refresh()
                except Exception as error:
                    with self.lock:
                        self._dump_state = {'state': 'cancelled' if self._dump_cancel.is_set() else 'error', 'message': str(error), 'count': 0, 'path': ''}
                    self.log(f'[!] Offset dump: {error}')
                finally:
                    if process:
                        process.close()
            self._dump_thread = threading.Thread(target=worker, name='syntax-dumper', daemon=True)
            self._dump_thread.start()
        return {'ok': True}

    def cancel_dump(self):
        self._dump_cancel.set()
        return {'ok': True}

    def get_global_settings(self):
        try:
            return {'ok': True, **self.global_settings.snapshot()}
        except (OSError, ValueError) as error:
            return {'ok': False, 'error': error_message(error), 'items': []}

    def set_global_setting(self, owner, name, kind, value, create=False):
        try:
            return {'ok': True, **self.global_settings.set_value(owner, name, kind, value, bool(create))}
        except (OSError, ValueError) as error:
            return {'ok': False, 'error': error_message(error)}

    def delete_global_setting(self, owner, name):
        try:
            return {'ok': True, **self.global_settings.delete_value(owner, name)}
        except (OSError, ValueError) as error:
            return {'ok': False, 'error': error_message(error)}

    def get_fps_cap(self):
        try:
            snapshot = self.global_settings.snapshot()
            item = next((item for item in snapshot.get('items', ())
                if item['owner'] == 'UserGameSettings' and item['name'] == 'FramerateCap'), None)
            if item is None:
                raise ValueError('FramerateCap not found in GlobalSettings')
            return {'ok': True, 'cap': int(item['value']), 'path': snapshot['path']}
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def set_fps_cap(self, value):
        try:
            if type(value) not in (int, float) or not math.isfinite(value) or int(value) != value or not 30 <= int(value) <= 1000:
                raise ValueError('FPS cap must be a whole number from 30 to 1000')
            cap = int(value)
            result = self.global_settings.set_value('UserGameSettings', 'FramerateCap', 'int', str(cap), False)
            return {'ok': True, 'cap': cap, 'path': result['path']}
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def unlock_external(self, sequence):
        try:
            if not isinstance(sequence, str) or len(sequence) > 128 or not sequence.isascii():
                raise ValueError('Invalid sequence')
            if hashlib.sha256(sequence.encode('ascii')).hexdigest() != SYNENTER_HASH:
                raise ValueError('Invalid sequence')
            with self.lock:
                if self._closing:
                    raise ValueError('Application is closing')
                self.settings.set('synenter', True)
            for window in (self.window,):
                try:
                    if window is not None and window.events.loaded.is_set():
                        window.run_js('window.syntaxExternalUnlocked && window.syntaxExternalUnlocked()')
                except Exception:
                    self.log('[!] External navigation update failed')
            return {'ok': True, 'synenter': True}
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def begin_external_ack(self):
        with self.lock:
            if self._closing or not self.external.supported():
                return {'ok': False, 'error': 'Windows required'}
            if self.external.settings.read()['acknowledged']:
                return {'ok': True, 'acknowledged': True}
            self._external_ack_token = uuid.uuid4().hex
            self._external_ack_ready = time.monotonic() + 10
            return {'ok': True, 'token': self._external_ack_token, 'seconds': 10, 'acknowledged': False}

    def cancel_external_ack(self, token):
        with self.lock:
            if token == self._external_ack_token:
                self._external_ack_token = ''
                self._external_ack_ready = 0.0
            return {'ok': True}

    def confirm_external_ack(self, token):
        try:
            with self.lock:
                if self._closing or not self.external.supported():
                    raise ValueError('Windows required')
                if not isinstance(token, str) or not token or token != self._external_ack_token:
                    raise ValueError('Confirmation expired')
                remaining = self._external_ack_ready - time.monotonic()
                if remaining > 0:
                    return {'ok': False, 'error': 'Wait for the countdown', 'remaining': math.ceil(remaining)}
                self.external.settings.update(acknowledged=True)
                self._external_ack_token = ''
                self._external_ack_ready = 0.0
                return {'ok': True, 'acknowledged': True}
        except (OSError, ValueError, RuntimeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def get_external_frame(self, revision='', events=None, active=True, viewport=None):
        try:
            if self._closing or not self.external.settings.read()['enabled']:
                return {'ok': True, 'revision': '', 'frame': None}
            return self.external.frame(revision, events, active, viewport)
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def get_external_view(self, revision='', active=True):
        try:
            return self.external.view(revision, active)
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def set_external_setting(self, field, value):
        try:
            return self.external.set_setting(field, value)
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def external_command(self, action, values=None):
        try:
            if action == 'menu':
                raise ValueError('Use the External tab')
            return self.external.command(action, values)
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def lua_external_call(self, values):
        try:
            return self.external.lua_call(values)
        except (OSError, ValueError, TypeError, OverflowError) as error:
            return {'ok': False, 'error': str(error)[:240] or 'Lua bridge failed'}

    def get_lua_runtime(self):
        try:
            return {'ok': True, **load_lua_assets()}
        except (OSError, ValueError, UnicodeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def _lua_dialog(self, save=False, name='script.lua'):
        window = self._ui_window()
        if window is None:
            raise ValueError('Window is unavailable')
        import webview
        paths = window.create_file_dialog(webview.FileDialog.SAVE if save else webview.FileDialog.OPEN,
            save_filename=name if save else '', allow_multiple=False,
            file_types=('Lua (*.lua;*.luau)', 'Text (*.txt)'))
        if not paths:
            return None
        return Path(paths[0] if isinstance(paths, (list, tuple)) else paths)

    def load_lua_script(self):
        try:
            path = self._lua_dialog()
            if path is None:
                return {'ok': False, 'cancelled': True}
            source = validate_lua_source(read_limited(path, 65536).decode('utf-8-sig'))
            return {'ok': True, 'source': source, 'name': path.name}
        except (OSError, ValueError, UnicodeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def save_lua_script(self, source, name='script.lua'):
        pending = None
        try:
            source = validate_lua_source(source)
            name = name.replace('\\', '/').rsplit('/', 1)[-1] if isinstance(name, str) else 'script.lua'
            name = name if name and len(name) <= 120 and '\x00' not in name else 'script.lua'
            path = self._lua_dialog(save=True, name=name)
            if path is None:
                return {'ok': False, 'cancelled': True}
            pending = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
            pending.write_bytes(source.encode('utf-8'))
            replace_shared_file(pending, path)
            return {'ok': True, 'name': path.name}
        except (OSError, ValueError, UnicodeError) as error:
            return {'ok': False, 'error': error_message(error)}
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)

    def apply_menu_opacity(self, value=None):
        try:
            value = normalize_menu_opacity(self.settings.get('menu_opacity') if value is None else value)
            if self.window is None:
                return {'ok': True, 'value': value, 'pending': True}
            if sys.platform != 'win32':
                if value != 1:
                    raise RuntimeError('Windows opacity required')
                return {'ok': True, 'value': value}
            self._apply_window_opacity(self.window, value)
        except Exception as error:
            self.log('[!] ' + str(error))
            return {'ok': False, 'error': error_message(error)}
        return {'ok': True, 'value': value}

    @staticmethod
    def _apply_window_opacity(window, value):
        native = window.native
        if native is None:
            raise RuntimeError('Window is unavailable')

        def apply():
            if native.IsDisposed:
                raise RuntimeError('Window is closed')
            handle = native_window_handle(native)
            previous = native.Opacity
            try:
                native.Opacity = value
                set_opacity(handle, value)
            except Exception:
                native.Opacity = previous
                raise
        if native.InvokeRequired:
            from System import Action
            native.Invoke(Action(apply))
        else:
            apply()

    def _wallpaper_preferences(self, filename, name=None):
        if not isinstance(filename, str):
            raise ValueError('Invalid wallpaper')
        if not filename:
            return {'wallpaper': '', 'wallpaper_name': ''}
        preset = builtin_wallpaper_name(filename)
        if preset:
            return {'wallpaper': filename, 'wallpaper_name': preset}
        path = wallpaper_path(wallpaper_directory(self.settings.directory), filename)
        wallpaper_uri(path)
        names = self.settings.get('wallpaper_names')
        display = wallpaper_display_name(name if name is not None else names.get(filename), filename)
        names.pop(filename, None)
        names = dict(list(names.items())[-255:])
        names[filename] = display
        return {'wallpaper': filename, 'wallpaper_name': display, 'wallpaper_names': names}

    def list_wallpapers(self):
        try:
            with self.lock:
                directory = wallpaper_directory(self.settings.directory)
                current = self.settings.get('wallpaper')
                names = self.settings.get('wallpaper_names')
                url = ''
                presets = builtin_wallpapers()
                preset = next((item for item in presets if item['id'] == current), None)
                if preset:
                    url = preset['url']
                elif current:
                    try:
                        url = wallpaper_uri(wallpaper_path(directory, current))
                    except (OSError, ValueError):
                        current = ''
                        self.settings.set_many({'wallpaper': '', 'wallpaper_name': ''})
                name = preset['name'] if preset else wallpaper_display_name(names.get(current, self.settings.get('wallpaper_name')), current) if current else ''
                items = []
                for path in wallpaper_files(directory, current):
                    try:
                        items.append({'file': path.name, 'name': wallpaper_display_name(names.get(path.name), path.name),
                            'selected': path.name == current, 'url': wallpaper_uri(path, True)})
                    except (OSError, ValueError):
                        continue
                suggestions = [{**item, 'selected': item['id'] == current, 'builtin': True} for item in presets]
                return {'ok': True, 'wallpapers': items, 'suggestions': suggestions, 'current': current, 'name': name, 'url': url}
        except (OSError, ValueError) as error:
            return {'ok': False, 'error': error_message(error)}

    def import_wallpaper(self, name, data_url):
        try:
            if not isinstance(name, str) or not 1 <= len(name) <= 255:
                raise ValueError('Invalid image name')
            if not isinstance(data_url, str) or len(data_url) > 4 * ((WALLPAPER_LIMIT + 2) // 3) + 64:
                raise ValueError('Image too large')
            header, separator, encoded = data_url.partition(',')
            if not separator or not re.fullmatch('data:image/(?:png|jpe?g|webp|gif|bmp);base64', header):
                raise ValueError('Invalid image data')
            if len(encoded) > 4 * ((WALLPAPER_LIMIT + 2) // 3):
                raise ValueError('Image too large')
            raw = base64.b64decode(encoded, validate=True)
            if not 0 < len(raw) <= WALLPAPER_LIMIT:
                raise ValueError('Image too large')
            with self.lock:
                content = wallpaper_png(raw)
                directory = wallpaper_directory(self.settings.directory)
                directory.mkdir(parents=True, exist_ok=True)
                filename = wallpaper_filename(name)
                path = directory / filename
                if path.exists() or path.is_symlink():
                    raise ValueError('Wallpaper already exists')
                temporary = directory / (filename + '.tmp')
                installed = False
                written = False
                try:
                    with temporary.open('xb') as stream:
                        written = True
                        stream.write(content)
                    replace_shared_file(temporary, path)
                    installed = True
                    self.settings.set_many(self._wallpaper_preferences(filename, name))
                except Exception:
                    if installed:
                        path.unlink(missing_ok=True)
                        wallpaper_cache_clear(path)
                    raise
                finally:
                    if written:
                        temporary.unlink(missing_ok=True)
                return self.list_wallpapers()
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def select_wallpaper(self, filename):
        try:
            with self.lock:
                self.settings.set_many(self._wallpaper_preferences(filename))
                return self.list_wallpapers()
        except (OSError, ValueError, TypeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def save_preferences(self, rpc, motion, snow=True, theme=None, tray=None, startup=None, LockF=None, auto_update=None, external_enabled=None, stream_proof=None, wallpaper=None, custom_color=None, menu_opacity=None, wallpaper_tint=None, potato=None, square_corners=None):
        try:
            with self.lock:
                previous = {key: self.settings.get(key) for key in PREFERENCE_KEYS}
                if stream_proof is not None and type(stream_proof) is not bool:
                    raise ValueError('Invalid capture preference')
                if external_enabled is not None and type(external_enabled) is not bool:
                    raise ValueError('Invalid External preference')
                if wallpaper_tint is not None and type(wallpaper_tint) is not bool:
                    raise ValueError('Invalid wallpaper tint')
                if square_corners is not None and type(square_corners) is not bool:
                    raise ValueError('Invalid rounded corners preference')
                values = {'rpc': bool(rpc), 'motion': bool(motion), 'snow': bool(snow)}
                if potato is not None and type(potato) is not bool:
                    raise ValueError('Invalid Potato mode preference')
                if potato is not None:
                    values['potato'] = potato
                if LockF is not None:
                    values['LockF'] = bool(LockF)
                if theme is not None:
                    if theme not in (*THEMES, 'custom'):
                        raise ValueError('Unknown color theme')
                    values['theme'] = theme
                if custom_color is not None:
                    color = normalize_color(custom_color, '')
                    if not color and custom_color != '':
                        raise ValueError('Invalid color')
                    values['custom_color'] = color
                if menu_opacity is not None:
                    values['menu_opacity'] = normalize_menu_opacity(menu_opacity)
                if wallpaper is not None and wallpaper != previous['wallpaper']:
                    values.update(self._wallpaper_preferences(wallpaper))
                for key, value in (('tray', tray), ('startup', startup), ('auto_update', auto_update), ('external_enabled', external_enabled), ('stream_proof', stream_proof), ('wallpaper_tint', wallpaper_tint), ('square_corners', square_corners)):
                    if value is not None:
                        values[key] = bool(value)
                for key in values:
                    if key not in previous:
                        previous[key] = self.settings.get(key)
                changed = {key: value for key, value in values.items() if value != previous[key]}
                if changed.get('external_enabled'):
                    if not self.external.supported():
                        raise ValueError('Windows required')
                    if not self.external.settings.read()['acknowledged']:
                        raise ValueError('External confirmation required')
                external_only = all(value is None for value in (theme, tray, startup, LockF, auto_update, stream_proof, wallpaper, custom_color, menu_opacity, wallpaper_tint, potato, square_corners))
                rollback = []
                try:
                    if changed.get('tray'):
                        old_icon = self.desktop.icon
                        self.desktop.start()
                        if old_icon is None and self.desktop.icon is not None:
                            rollback.append((self.desktop._cancel_start, (self.desktop.icon,), {}))
                        if self.desktop.icon is None or not self.desktop.ready.wait(2):
                            raise ValueError('System tray unavailable')
                    if 'startup' in changed:
                        rollback.append((set_startup, (previous['startup'], Path(__file__)), {}))
                        set_startup(changed['startup'], Path(__file__))
                    if 'stream_proof' in changed:
                        rollback.append((self.desktop.set_stream_proof, (previous['stream_proof'],), {}))
                        self.desktop.set_stream_proof(changed['stream_proof'])
                        rollback.append((self.external.settings.update, (), {'stream_proof': previous['stream_proof']}))
                        self.external.settings.update(stream_proof=changed['stream_proof'])
                    if 'menu_opacity' in changed:
                        rollback.append((self.apply_menu_opacity, (previous['menu_opacity'],), {}))
                        result = self.apply_menu_opacity(changed['menu_opacity'])
                        if not result['ok']:
                            raise RuntimeError(result['error'])
                    if external_enabled is not None and ('external_enabled' in changed or not changed and external_only):
                        rollback.append((self.external.configure, (previous['external_enabled'],), {}))
                        self.external.configure(bool(external_enabled))
                    if 'LockF' in changed:
                        rollback.append((self.controller.set_LockF, (previous['LockF'],), {}))
                        self.controller.set_LockF(changed['LockF'])
                    self.settings.set_many(changed)
                except Exception:
                    for action, args, kwargs in reversed(rollback):
                        try:
                            result = action(*args, **kwargs)
                            if isinstance(result, dict) and result.get('ok') is False:
                                self.log('[!] Preference rollback failed')
                        except Exception as error:
                            self.log('[!] Rollback: ' + error_message(error))
                    raise
                if self._services_started and changed.get('rpc'):
                    self._start_rpc()
                if self._services_started and changed.get('auto_update'):
                    self._start_auto_updates()
                selected_theme = values.get('theme', previous['theme'])
                if 'theme' in changed or selected_theme == 'custom' and 'custom_color' in changed:
                    self.desktop.set_theme(selected_theme)
                preferences = self.settings.preferences()
                color = normalize_color(preferences['custom_color']) if selected_theme == 'custom' else ''
                custom = {'color': color, 'accent': accent_color(color) if color else '', 'logoTheme': nearest_theme(color) if color else 'purple'}
                return {'ok': True, 'preferences': preferences, 'menu_opacity': preferences['menu_opacity'], 'custom': custom}
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            return {'ok': False, 'error': error_message(error)}

    def _notify_update(self, force=False):
        now = time.monotonic()
        with self.lock:
            self._startup_state['update_state'] = self.update.get('state', 'pending')
            if self._closing or not force and now - self._update_notified < 0.2:
                return
            self._update_notified = now
            update = copy.deepcopy(self.update)
        if self.window:
            try:
                if self.window.events.loaded.is_set():
                    self.window.run_js('window.syntaxUpdate && window.syntaxUpdate(' + json.dumps(update) + ')')
            except Exception:
                pass

    def check_updates(self):
        if self._closing or not self._update_lock.acquire(blocking=False):
            return {'ok': True, 'busy': True}
        owner, repo = (GITHUB_OWNER, GITHUB_REPO)
        self._startup_checked.clear()
        with self.lock:
            self.update = {'state': 'checking', 'current': VERSION, 'latest': '', 'url': '', 'error': ''}
        self._notify_update(True)

        def worker():
            try:
                result = check_release(owner, repo)
                with self.lock:
                    self.update = result
            except Exception as error:
                result = {'state': 'error', 'current': VERSION, 'latest': '', 'url': '', 'error': error_message(error)}
                with self.lock:
                    self.update = result
            finally:
                self._notify_update(True)
                self._update_lock.release()
                self._startup_checked.set()
            if self._startup_state.get('state') == 'update_available' and result.get('state') != 'available' and not self._closing:
                self._start_services()
        threading.Thread(target=worker, name='syntax-updates', daemon=True).start()
        return {'ok': True}

    def install_update(self):
        if sys.platform != 'win32' or not getattr(sys, 'frozen', False):
            return {'ok': False, 'error': 'Packaged application required'}
        if self._closing or not self._update_lock.acquire(blocking=False):
            return {'ok': True, 'busy': True}
        with self.lock:
            release = copy.deepcopy(self.update)
            if release.get('state') != 'available' or release.get('asset') != UPDATE_ARCHIVE_NAME:
                self._update_lock.release()
                return {'ok': False, 'error': 'No update available'}
            self.update.update(state='downloading', received=0, error='')
        self._notify_update(True)

        def worker():
            manifest = None
            data = None
            try:
                def progress(received, total):
                    with self.lock:
                        self.update.update(received=received, size=total)
                    self._notify_update()
                manifest, data = prepare_update(release, Path(sys.executable), self.settings.directory, self._update_stop, progress)
                with self.lock:
                    self.update['state'] = 'preparing'
                self._notify_update(True)
                helper = subprocess.Popen([data['source'], '--finish-update', str(manifest)], close_fds=True,
                                          creationflags=0x00000008 | 0x00000200,
                                          env={**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'})
                ready = manifest.parent / 'ready.json'
                deadline = time.monotonic() + 30
                while True:
                    if self._update_stop.is_set():
                        raise RuntimeError('Update cancelled')
                    if ready.exists():
                        status = config_json(read_limited(ready, 4096))
                        if not isinstance(status, dict) or status.get('token') != data['token'] or status.get('state') != 'ready':
                            raise RuntimeError('Update helper failed')
                        break
                    if helper.poll() is not None:
                        raise RuntimeError('Update helper exited')
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Update preparation timed out')
                    self._update_stop.wait(0.1)
                with self.lock:
                    self.update['state'] = 'restarting'
                self._notify_update(True)
                if self._update_stop.wait(0.35):
                    raise RuntimeError('Update cancelled')
                self._installing_update = True
                self.desktop.exit()
            except Exception as error:
                self._installing_update = False
                try:
                    if manifest is not None:
                        (manifest.parent / 'cancel').touch()
                    if data is not None:
                        Path(data['pending']).unlink(missing_ok=True)
                except OSError:
                    pass
                with self.lock:
                    self.update = {**release, 'state': 'error', 'error': error_message(error)}
                self._notify_update(True)
                self.log('[!] Update failed: ' + error_message(error))
            finally:
                self._update_lock.release()
        threading.Thread(target=worker, name='syntax-update-install', daemon=True).start()
        return {'ok': True}

    def open_release(self):
        with self.lock:
            url = self.update.get('url', '')
        if url:
            webbrowser.open(url)
            return {'ok': True}
        return {'ok': False, 'error': 'Release not found'}

    def _catalog_hints(self):
        hints = {}
        for preset in self.presets:
            for name, value in preset['flags'].items():
                row = normalize_flag(name, value)
                hints[row['suffix']] = row
        with self.lock:
            hints.update({row['suffix']: copy.deepcopy(row) for row in self.rows if not row.get('needs_type')})
        return hints

    def _catalog_item(self, entry, hints):
        prefix, clean = flag_parts(entry['name'])
        hint = hints.get(clean)
        prefix = prefix or self.prefixes.mapping.get(clean, '') or (hint['prefix'] if hint else '')
        default = self.flag_defaults.find(entry['name'], prefix)
        if default:
            prefix = flag_parts(default[0])[0] or prefix
        name = prefix + clean
        value = default[1] if default else '***'
        return {**entry, 'clean': clean, 'full_name': name, 'type': flag_type(name, value) if prefix else 'unknown', 'value': value, 'has_default': default is not None}

    def get_catalog(self, query='', page=0, limit=60, force=False):
        try:
            self._start_catalog()
            try:
                prefix, clean = flag_parts(query)
                query = clean if prefix else query
            except ValueError:
                pass
            result = self.catalog.search(query, page, limit, force)
            self.flag_defaults.load(force)
            hints = self._catalog_hints()
            return {'ok': True, **result, 'revision': self.catalog.revision, 'values_error': self.flag_defaults.error, 'items': [self._catalog_item(entry, hints) for entry in result['items']]}
        except Exception as error:
            return {'ok': False, 'error': str(error)[:240] or 'Offsets unavailable',
                'offsets': self.offset_store.snapshot()}

    def add_catalog_flag(self, name):
        try:
            entry = self.catalog.find(str(name))
            if entry is None:
                raise ValueError('FFlag not found')
            self.flag_defaults.load()
            metadata = self._catalog_item(entry, self._catalog_hints())
            with self.lock:
                if any((row['suffix'] == metadata['clean'] for row in self.rows)):
                    return {'ok': True, 'count': len(self.rows)}
                value = metadata['value'] if metadata['has_default'] else 'true' if metadata['type'] == 'bool' else '' if metadata['type'] in ('string', 'unknown') else '0'
                row = normalize_flag(metadata['full_name'], value, source='catalog')
                if metadata['type'] == 'unknown':
                    row.update(type='unknown', needs_type=True, enabled=False)
                return self._commit([row] + self.rows)
        except Exception as error:
            return {'ok': False, 'error': error_message(error)}

    def set_flag_type(self, name, kind):
        try:
            prefixes = {'bool': 'FFlag', 'int': 'FInt', 'float': 'FFloat', 'string': 'FString', 'log': 'FLog'}
            if kind not in prefixes:
                raise ValueError('Invalid FFlag type')
            with self.lock:
                rows = copy.deepcopy(self.rows)
                row = next((row for row in rows if row['id'] == name or row['name'] == name), None)
                if row is None:
                    raise ValueError('FFlag not found')
                prefix = ('D' if row['prefix'].startswith('D') else '') + prefixes[kind]
                value = row['value']
                if row.get('needs_type') or kind != row['type']:
                    value = 'true' if kind == 'bool' else '' if kind == 'string' else '0'
                replacement = normalize_flag(prefix + row['suffix'], value, row['enabled'] or row.get('needs_type', False), row['source'])
                replacement['id'] = row['id']
                rows[rows.index(row)] = replacement
                return self._commit(rows)
        except (ValueError, OSError) as error:
            return {'ok': False, 'error': error_message(error)}

    def open_discord(self):
        webbrowser.open(DISCORD_URL)
        return {'ok': True}

    def open_catalog_source(self):
        if self.offset_store.source == 'local':
            path = self.offset_store.directory
            path.mkdir(parents=True, exist_ok=True)
            if sys.platform == 'win32':
                os.startfile(str(path))
            else:
                webbrowser.open(path.as_uri())
        else:
            webbrowser.open(self.offset_store.url)
        return {'ok': True}

    def _ui_window(self):
        return getattr(self._ui_context, 'window', self.window)

    def minimize_window(self):
        if self.window:
            if not self.settings.get('tray') or not self.desktop.hide():
                self.window.minimize()
                self.set_window_activity(False)
        return {'ok': True}

    def set_window_activity(self, active):
        active = bool(active)
        changed, self.window_active = active != self.window_active, active
        if active:
            set_browser_memory(self.window, True)
        if self.window:
            try:
                self.window.run_js('window.syntaxWindowActive && window.syntaxWindowActive(' + ('true' if active else 'false') + ')')
            except Exception:
                pass
        if not active:
            set_browser_memory(self.window, False)
            if changed:
                trim_process_memory()

    def close_window(self):
        if self.window:
            self.window.destroy()
        return {'ok': True}

class UiBridge:

    def __init__(self, app):
        names = ('add_catalog_flag', 'add_flag', 'add_prefixes', 'apply_community', 'apply_flags', 'apply_menu_opacity', 'apply_preset', 'begin_external_ack', 'cancel_external_ack', 'confirm_external_ack', 'cancel_dump', 'check_updates', 'clear_flags', 'close_window', 'complete_startup', 'debloat_draft', 'debloat_flags', 'debloat_presets', 'delete_flag', 'delete_global_setting', 'dump_offsets', 'edit_flag', 'export_flags', 'external_command', 'get_catalog', 'get_community', 'get_external_frame', 'get_external_view', 'get_fps_cap', 'get_global_settings', 'get_presets', 'get_raw_flags', 'get_state', 'import_flag_documents', 'import_wallpaper', 'inspect_flags', 'install_update', 'list_wallpapers', 'load_flags', 'load_preset_json', 'minimize_window', 'open_catalog_source', 'open_discord', 'open_release', 'refresh_configs', 'save_preferences', 'save_preset', 'select_offset_source', 'select_wallpaper', 'set_external_setting', 'set_flag_type', 'set_fps_cap', 'set_global_setting', 'set_offset_url', 'set_raw_flags', 'show_main_window', 'sync_offsets', 'toggle_flag', 'validate_flags')
        names += ('get_lua_runtime', 'load_lua_script', 'save_lua_script', 'lua_external_call', 'unlock_external', 'uninject_flags')
        for name in names:
            method = getattr(app, name)
            setattr(self, name, method)

class ExternalUnlockInput:

    def __init__(self):
        self.down = set()
        self.values = []
        self.logical_values = []
        self.blocked = False
        self.candidates = deque(maxlen=2)
        self.native = None
        self.hook = None
        self.callback = None
        self.thread = None
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.error = None
        self.disabled = False
        self.lock = threading.RLock()

    def feed(self, key, pressed, scan=0):
        if pressed:
            if self.down:
                self.values.clear()
                self.logical_values.clear()
                self.blocked = True
            self.down.add(key)
            return
        if key not in self.down:
            return
        self.down.remove(key)
        if self.blocked:
            if not self.down:
                self.blocked = False
            return
        mapped = {0x1D: 17, 0x1C: 13, 0x1F: 83, 0x15: 89, 0x31: 78, 0x14: 84,
            0x1E: 65, 0x2D: 88, 0x23: 72}.get(scan & 0xFF, key) if scan else key
        for code, values in ((mapped, self.values), (key, self.logical_values)):
            token = 'control' if code in (17, 162, 163) else 'enter' if code == 13 else chr(code).lower() if 48 <= code <= 57 or 65 <= code <= 90 else ''
            if token == 'control' or not token:
                values.clear()
            if not token or not values and token != 'control':
                continue
            values.append(token)
            if len(values) == 11:
                sequence = '|'.join(values)
                if sequence not in self.candidates:
                    self.candidates.append(sequence)
                values.clear()

    def take(self):
        try:
            return self.candidates.popleft()
        except IndexError:
            return None

    def listen(self):
        with self.lock:
            if self.disabled:
                return
            if self.thread is not None:
                if self.thread.is_alive():
                    return
                error = self.error
                self.close()
                if error:
                    raise error
            if self.hook:
                self._release()
            self.stop.clear()
            self.ready.clear()
            self.error = None

            def run():
                try:
                    self.start()
                    self.ready.set()
                    while not self.stop.wait(0.01):
                        self.pump()
                except Exception as error:
                    self.error = error
                finally:
                    try:
                        self._release()
                    except OSError as error:
                        self.error = self.error or error
                    self.ready.set()

            self.thread = threading.Thread(target=run, name='syntax-unlock-input', daemon=True)
            self.thread.start()
            if not self.ready.wait(2):
                self.close()
                raise OSError('Keyboard shortcut startup timed out')
            if self.error:
                error = self.error
                self.close()
                raise error

    def start(self):
        if self.hook:
            return
        native = external_windows_api()
        self.down = {key for key in range(8, 256) if key not in (16, 17, 18) and native.user.GetAsyncKeyState(key) & 0x8000}
        self.blocked = bool(self.down)

        def dispatch(code, message, address):
            if code == 0 and address and message in (0x100, 0x101, 0x104, 0x105):
                data = ctypes.cast(address, ctypes.POINTER(wintypes.DWORD))
                self.feed(data[0], message in (0x100, 0x104), data[1])
            return native.user.CallNextHookEx(self.hook, code, message, address)

        self.callback = native.hook_callback(dispatch)
        self.hook = native.user.SetWindowsHookExW(13, self.callback, native.kernel.GetModuleHandleW(None), 0)
        if not self.hook:
            self.callback = None
            raise OSError('Keyboard shortcut unavailable')
        self.native = native

    def pump(self):
        if self.native is None or not self.hook:
            return
        message = wintypes.MSG()
        for unused in range(128):
            if not self.native.user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                break
            self.native.user.TranslateMessage(ctypes.byref(message))
            self.native.user.DispatchMessageW(ctypes.byref(message))

    def _release(self):
        if self.hook and not self.native.user.UnhookWindowsHookEx(self.hook):
            raise OSError('Keyboard shortcut cleanup failed')
        self.hook = self.callback = self.native = None
        self.down.clear()
        self.values.clear()
        self.logical_values.clear()
        self.candidates.clear()
        self.blocked = False

    def close(self):
        with self.lock:
            self.stop.set()
            if self.thread is not None and self.thread is not threading.current_thread():
                self.thread.join(timeout=1)
                if self.thread.is_alive():
                    raise OSError('Keyboard shortcut cleanup timed out')
            self._release()
            self.thread = None

    def shutdown(self):
        with self.lock:
            self.disabled = True
            self.close()

class ExternalUnlockService:

    def __init__(self, app):
        self.app = app
        self.stop = threading.Event()
        self.thread = None
        self.unlock_input = ExternalUnlockInput()

    def start(self):
        if sys.platform == 'win32' and self.thread is None and not self.stop.is_set():
            self.thread = threading.Thread(target=self._listen, name='syntax-unlock', daemon=True)
            self.thread.start()

    def _listen(self):
        unlock_retry = -math.inf
        try:
            while not self.stop.wait(1 / 30):
                try:
                    if time.monotonic() >= unlock_retry:
                        if self.app.settings.unlocked():
                            self.unlock_input.shutdown()
                            return
                        self.unlock_input.listen()
                        sequence = self.unlock_input.take()
                        if sequence:
                            result = self.app.unlock_external(sequence)
                            if not result['ok'] and result['error'] != 'Invalid sequence':
                                self.app.log('[!] External unlock: ' + result['error'])
                except Exception as error:
                    unlock_retry = time.monotonic() + 5
                    self.app.log('[!] Keyboard shortcut: ' + error_message(error))
        finally:
            try:
                self.unlock_input.close()
            except OSError as error:
                self.app.log('[!] Keyboard shortcut: ' + error_message(error))

    def shutdown(self):
        self.stop.set()
        try:
            self.unlock_input.shutdown()
        except OSError as error:
            self.app.log('[!] Keyboard shortcut: ' + error_message(error))
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=1)

def prepare_wine_webview(webview):
    if sys.platform != 'win32':
        return None
    try:
        ctypes.WinDLL('ntdll').wine_get_version
    except (OSError, AttributeError):
        return None
    architecture = 'win-arm64' if os.environ.get('PROCESSOR_ARCHITECTURE', '').lower() == 'arm64' else 'win-x64' if struct.calcsize('P') == 8 else 'win-x86'
    loader = Path(webview.__file__).resolve().parent / 'lib' / 'runtimes' / architecture / 'native' / 'WebView2Loader.dll'
    return ctypes.WinDLL(str(loader))

def main(initial_page='flags', directory=None):
    directory = Path(directory if directory is not None else data_directory())
    page_request = directory / 'launch-page.json'
    if initial_page == 'external':
        directory.mkdir(parents=True, exist_ok=True)
        atomic_json(page_request, {'page': 'external', 'created': time.time()}, indent=None)
    instance = SingleInstance(directory)
    if not instance.primary:
        instance.close()
        return
    import webview
    configure_logging(directory)
    app = Api(directory, background='--background' in sys.argv)
    html = render_html(app.settings.preferences(), initial_page=initial_page)
    window = webview.create_window(APP_NAME + ' ' + DISPLAY_VERSION, html=html, js_api=UiBridge(app), width=380, height=210, min_size=(380, 210), frameless=True, easy_drag=False, hidden=True, background_color='#0d0d0f')
    app.window = window
    window.events.closing += app.desktop.closing
    window.events.minimized += lambda: app.set_window_activity(False)
    window.events.restored += lambda: app.set_window_activity(True)
    window.events.maximized += lambda: app.set_window_activity(True)
    window.events.shown += lambda: app.set_window_activity(True)
    window.events.resized += lambda width, height: round_window(window)
    startup_error = ''

    def open_page():
        try:
            request = config_json(read_limited(page_request, 4096))
            page_request.unlink(missing_ok=True)
            if isinstance(request, dict) and request.get('page') == 'external' and 0 <= time.time() - request.get('created', 0) < 30:
                window.run_js('switchPage("external");')
        except (OSError, ValueError, TypeError):
            pass

    def restore():
        open_page()
        app.desktop.restore()

    def start():
        nonlocal startup_error
        if not window.events.loaded.wait(30):
            startup_error = 'WebView2 loading timed out (30s).'
            app.log('[!] ' + startup_error)
            app.desktop.exiting = True
            window.destroy()
            return
        if app._closing:
            return
        with app.lock:
            if not app._main_window_shown:
                set_window_layout(window)
            app.apply_menu_opacity()
        open_page()
        if not app._background:
            window.show()
        try:
            app.desktop.set_stream_proof(app.settings.get('stream_proof'))
        except RuntimeError as error:
            app.log('[!] ' + str(error))
            app.settings.set('stream_proof', False)
            app.external.settings.update(stream_proof=False)
        instance.listen(restore)
        if app._background:
            app.set_window_activity(False)
    window.events.closed += app.unlock_service.shutdown
    try:
        app.unlock_service.start()
        app.start()
        wine_webview_loader = prepare_wine_webview(webview)
        webview.start(start, debug='--debug' in sys.argv, gui='edgechromium' if sys.platform == 'win32' else None)
    except Exception as error:
        startup_error = 'Window initialization failed: ' + str(error)
        app.log('[!] ' + startup_error)
    finally:
        instance.close()
        app.shutdown()
    if startup_error:
        if sys.platform == 'win32':
            user = ctypes.WinDLL('user32')
            user.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
            user.MessageBoxW.restype = ctypes.c_int
            user.MessageBoxW(None, startup_error + '\n\nLog: ' + str(directory / 'syntax.log'), APP_NAME + ' startup failed', 0x10)
        else:
            print(startup_error, file=sys.stderr)
        raise SystemExit(1)
ROOT = Path(__file__).resolve().parent
SOURCES = ('main.py',)
ASSETS = ('ui.html', 'syntax.ico', 'configs', 'external-assets', 'lua-vm')

def wine_path(path):
    return subprocess.check_output(['winepath', '-w', str(path)], text=True, stderr=subprocess.DEVNULL, timeout=30).strip()

def python_command():
    if sys.platform == 'win32':
        return [sys.executable]
    if not shutil.which('wine'):
        raise RuntimeError('Wine is required')
    executable = os.environ.get('SYNTAX_WINDOWS_PYTHON')
    if not executable:
        prefix = Path(os.environ.get('WINEPREFIX', Path.home() / '.wine'))
        candidates = sorted((prefix / 'drive_c' / 'Program Files').glob('Python*/python.exe'))
        executable = wine_path(candidates[-1]) if candidates else 'python'
    return ['wine', executable]

def backup_executable(path):
    path = Path(path)
    if not path.exists():
        print('First build.')
        return None
    directory = path.parent / 'backup'
    directory.mkdir(parents=True, exist_ok=True)
    stamp = int(time.time())
    while True:
        target = directory / (path.stem + '_' + str(stamp) + path.suffix)
        try:
            with path.open('rb') as source, target.open('xb') as backup:
                shutil.copyfileobj(source, backup, 1024 * 1024)
            break
        except FileExistsError:
            stamp = max(stamp + 1, time.time_ns() // 1000000)
    if executable_digest(path) != executable_digest(target):
        raise ValueError('Backup verification failed')
    print('Verified backup: ' + str(target))
    return target

def build_windows():
    command = python_command()
    backup_executable(ROOT / EXECUTABLE_NAME)
    environment = {**os.environ, 'WINEDEBUG': '-all', 'PYTHONIOENCODING': 'utf-8'}
    with tempfile.TemporaryDirectory(prefix='syntax-build-') as directory:
        stage = Path(directory)
        for filename in SOURCES + ASSETS:
            if (ROOT / filename).is_dir():
                shutil.copytree(ROOT / filename, stage / filename)
            else:
                shutil.copy2(ROOT / filename, stage / filename)
        target = str(stage) if sys.platform == 'win32' else wine_path(stage)
        runtime = subprocess.check_output(command + ['-c', 'import sys;print(sys.prefix)'], cwd=stage,
            env=environment, text=True, stderr=subprocess.DEVNULL, timeout=45).strip()
        args = ['-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed', '--name', Path(EXECUTABLE_NAME).stem, '--collect-all', 'webview', '--collect-all', 'pypresence', '--hidden-import', 'pystray._win32', '--hidden-import', 'PIL.IcoImagePlugin', '--exclude-module', 'numpy', '--exclude-module', 'tkinter', '--exclude-module', 'win32ui', '--hidden-import', 'pymem', '--hidden-import', 'pymem.process', '--icon', target + '/syntax.ico', '--paths', target, '--distpath', target + '/dist', '--workpath', target + '/build', '--specpath', target]
        runtime_dll = Path(runtime) / 'msvcp140.dll'
        if not runtime_dll.is_file() and sys.platform == 'win32':
            system_root = Path(os.environ.get('WINDIR', r'C:\Windows'))
            candidates = (system_root / 'System32' / 'msvcp140.dll', system_root / 'SysWOW64' / 'msvcp140.dll')
            runtime_dll = next((candidate for candidate in candidates if candidate.is_file()), runtime_dll)
        if runtime_dll.is_file():
            args.extend(['--add-binary', str(runtime_dll) + ';.'])
        for filename in ASSETS:
            args.extend(['--add-data', target + '/' + filename + ';' + (filename if (ROOT / filename).is_dir() else '.')])
        args.append(target + '/main.py')
        subprocess.run(command + args, cwd=stage, env=environment, check=True)
        subprocess.run(command + [target + '/main.py', '--verify-package', target + '/dist/' + EXECUTABLE_NAME, target], cwd=stage, env=environment, check=True)
        output = ROOT / EXECUTABLE_NAME
        pending = output.with_suffix('.exe.tmp')
        shutil.copy2(stage / 'dist' / EXECUTABLE_NAME, pending)
        os.replace(pending, output)
        for path in ROOT.iterdir():
            if path.name.lower() == EXECUTABLE_NAME.lower() and path.name != EXECUTABLE_NAME:
                if path.samefile(output):
                    temporary = output.with_suffix('.case.tmp')
                    os.replace(path, temporary)
                    os.replace(temporary, output)
                else:
                    path.unlink()
        print(f'Built: {output}')

def check_source():
    if not getattr(sys, 'frozen', False):
        for filename in SOURCES:
            check_python_source((ROOT / filename).read_text(encoding='utf-8'))
    html = render_html()
    assert 'lang="en"' in html
    assert 'data:image/x-icon;base64,' in html
    assert '<script src=' not in html
    assert GITHUB_OWNER == 'Astraliscute' and GITHUB_REPO == 'Syntax'
    repository_configs = RepositoryConfigs(RESOURCES, Path(tempfile.gettempdir()) / 'syntax-source-check')
    snapshot = repository_configs.load_bundled(Api._validate_repository_file)
    assert len(snapshot['manifest']['packs']) >= 3
    verify_external_assets(RESOURCES)
    verify_lua_assets(RESOURCES)
    print('Source verification passed.')

def verify_external_assets(resources):
    from PIL import Image
    directory = Path(resources) / 'external-assets'
    manifest = config_json(read_limited(directory / 'manifest.json', 16384))
    paths = sorted((directory / 'icons').iterdir(), key=lambda path: path.name)
    if manifest.get('schema') != 1 or manifest.get('count') != 618 or len(paths) != manifest['count']:
        raise ValueError('Invalid external asset count')
    digest = hashlib.sha256()
    for path in paths:
        if path.suffix != '.png' or not NAME_RE.fullmatch(path.stem) or not path.is_file() or path.stat().st_size > 131072:
            raise ValueError('Invalid external asset')
        with Image.open(path) as image:
            if image.format != 'PNG' or image.mode != 'RGBA' or not 1 <= image.width <= 4096 or not 1 <= image.height <= 128:
                raise ValueError('Invalid external image')
            image.verify()
        digest.update((path.name + ':' + hashlib.sha256(path.read_bytes()).hexdigest() + '\n').encode())
    if digest.hexdigest() != manifest.get('sha256'):
        raise ValueError('External asset digest mismatch')
    return manifest

def check_python_source(source):
    import io
    import tokenize
    tree = ast.parse(source)
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            raise ValueError('Python comments found')
    if any((marker in source for marker in (chr(34) * 3, chr(39) * 3))):
        raise ValueError('Triple quotes found')
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and ast.get_docstring(node):
            raise ValueError('Docstring found')
        value = None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
        if isinstance(node, ast.JoinedStr):
            value = ''.join((item.value if isinstance(item, ast.Constant) else 'value' for item in node.values))
        if value is not None and len(value.split()) > 5:
            raise ValueError(f'Long text: line {node.lineno}')
    return tree

def verify_package(executable, resources):
    import importlib
    import marshal
    import types
    readers = importlib.import_module('PyInstaller.archive.readers')
    archive = readers.CArchiveReader(executable)
    resources = Path(resources)
    for filename in ('ui.html', 'syntax.ico'):
        assert archive.extract(filename) == (resources / filename).read_bytes(), filename
    archived = {name.replace(chr(92), '/'): name for name in archive.toc}
    native = {name.lower() for name in archived}
    for name in ('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll',
        'webview/lib/runtimes/win-x64/native/webview2loader.dll'):
        assert name in native, name
    for path in (resources / 'configs').rglob('*.json'):
        name = path.relative_to(resources).as_posix()
        assert name in archived, name
        assert archive.extract(archived[name]) == path.read_bytes(), name
    for directory in ('external-assets', 'lua-vm'):
        for path in (resources / directory).rglob('*'):
            if path.is_file():
                name = path.relative_to(resources).as_posix()
                assert name in archived, name
                assert archive.extract(archived[name]) == path.read_bytes(), name
    embedded = archive.open_embedded_archive('PYZ.pyz')
    modules = embedded.toc
    assert not any(name.lower().endswith('win32ui.pyd') for name in archive.toc)
    assert 'syntax_ingame' not in modules
    for name in ('pymem', 'pymem.process', 'pystray', 'pystray._win32', 'PIL.Image', 'PIL.ImageOps', 'PIL.ImageColor'):
        assert name in modules, name
    for name in ('syntax_imports', 'syntax_global_settings', 'syntax_external', 'syntax_external_ui', 'syntax_sources', 'syntax_desktop', 'release_engine', 'offset_catalog', 'updates'):
        assert name not in modules, name

    def normalize(code):
        constants = tuple((normalize(value) if isinstance(value, types.CodeType) else value for value in code.co_consts))
        return code.replace(co_filename='', co_consts=constants)
    for filename in SOURCES:
        source = (resources / filename).read_text(encoding='utf-8')
        name = Path(filename).stem
        packaged = marshal.loads(archive.extract(name))
        assert normalize(packaged) == normalize(compile(source, filename, 'exec')), filename
    print('Package verification passed.')

def run_tests():
    import io
    import types
    import unittest
    import xml.etree.ElementTree as ET
    from unittest.mock import MagicMock, Mock, patch
    syntax = sys.modules[__name__]
    THEO = '\n'.join(['version-1234567890abcdef', 'namespace FFlagOffsets{', 'namespace FFlagList{inline constexpr uintptr_t Pointer=0x1100;}', 'namespace FFlags{', 'inline constexpr uintptr_t First=0x2000;', 'inline constexpr uintptr_t Second=0x2010;', '}', '}'])
    EXTERNAL_FIXTURE_PROFILE = {'schema': 1, 'version': 'version-1234567890abcdef', 'source': 'theo',
        'offsets': {
            'Instance': {'Name': 0, 'NameContainer': 0x68, 'Parent': 0x60, 'ClassDescriptor': 0x18,
                'ClassName': 8, 'ChildrenStart': 0x70, 'ChildrenEnd': 8},
            'FakeDataModel': {'Pointer': 4352, 'RealDataModel': 0x1F8},
            'VisualEngine': {'Pointer': 4368, 'FakeDataModel': 0xAF0, 'ViewMatrix': 0x1B0, 'Dimensions': 0xB10},
            'DataModel': {'Workspace': 0x168, 'GameLoaded': 0x5B8, 'PlaceId': 0x1A0,
                'GameId': 0x198, 'CreatorId': 0x190, 'JobId': 0x108},
            'Player': {'LocalPlayer': 0x118, 'ModelInstance': 0x2A0, 'DisplayName': 0x120, 'Team': 0x2E0, 'UserId': 0xB8},
            'Humanoid': {'Health': 0x184, 'MaxHealth': 0x1A0, 'Walkspeed': 0x1C8, 'JumpPower': 0x19C,
                'JumpHeight': 0x198, 'HipHeight': 0x188, 'UseJumpPower': 0x1D9, 'RigType': 0x1B8},
            'BasePart': {'Primitive': 0x178, 'Transparency': 0x118},
            'Primitive': {'Rotation': 0xB0, 'Position': 0xD4, 'Size': 0x1C4, 'AssemblyLinearVelocity': 0xE0, 'Flags': 0x1BE},
            'PrimitiveFlags': {'Anchored': 2, 'CanCollide': 8, 'CanQuery': 32},
            'Camera': {'Position': 0xE4, 'Rotation': 0xC0, 'FieldOfView': 0x128, 'CameraSubject': 0xB0},
            'Workspace': {'CurrentCamera': 0x4A0, 'World': 0x3F8}, 'World': {'Gravity': 0x218},
            'Lighting': {'Brightness': 0x100, 'ClockTime': 0xB0, 'FogStart': 0x118,
                'FogEnd': 0x114, 'GlobalShadows': 0x132, 'Ambient': 0xB8, 'OutdoorAmbient': 0xE8},
            'Value': {'Value': 0xA0}, 'TaskScheduler': {}, 'RenderJob': {},
        }}

    class Response:

        def __init__(self, text):
            self.content = text.encode() if isinstance(text, str) else text

        def __enter__(self):
            return self

        def __exit__(self, *arguments):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            for start in range(0, len(self.content), size):
                yield self.content[start:start + size]

    class FakeInjector:
        created = []

        def __init__(self, pid, log):
            self.pid = pid
            self.is_attached = True
            self.values = {4096: '10', 8192: '20'}
            self.offsets = {'First': 4096, 'Second': 8192}
            self.writes = []
            self.live = {}
            self._verify_lock_running = False
            self.created.append(self)

        def get_roblox_base(self):
            return 1

        def fetch_offsets(self, force=False):
            return True

        def alive(self):
            return self.is_attached

        def scan_live_flags(self, names, force_rescan=False):
            self.live = {syntax.source_clean_name(name): [{'abs_addr': self.offsets[syntax.source_clean_name(name)]}] for name in names if syntax.source_clean_name(name) in self.offsets}
            return self.live

        def read_flag_at_address(self, kind, address):
            return self.values.get(address)

        def write_flag_at_address(self, kind, address, value):
            if not self.is_attached:
                raise AssertionError('Write after close')
            self.values[address] = value
            self.writes.append((address, value))
            return (True, 'OK')

        def close(self):
            self.is_attached = False

    class FakeManager:

        def __init__(self, log):
            self.injector = None
            self.turbo_thread = None
            self.active_flags = {}
            self.injection_active = False

        def stop(self):
            self.injection_active = False

        def start_turbo(self):
            raise AssertionError('Periodic writer must never start')

    def fake_engine(pids):
        return types.SimpleNamespace(FlagManager=FakeManager, AdvancedInjector=FakeInjector, clean_flag_name=syntax.source_clean_name, _mem_lock=threading.RLock(), find_roblox_processes=lambda: list(pids))

    class FixtureProcess:

        def __init__(self):
            self.base_address = 5368709120
            self.image_size = 131072
            self.identity = {'version': 'version-1234567890abcdef', 'timestamp': 123, 'image_size': self.image_size}
            self.sections = [{'rva': 4096, 'size': 65536, 'writable': True, 'executable': False}]
            self.memory = {self.base_address: bytearray(self.image_size), 2097152: bytearray(2097152)}
            self.read_count = 0
            self.running = True
            self.map = 2097152
            self.head = 2162688
            self.put64(self.base_address + 4352, self.map)
            self.put64(self.map, 1065353216)
            self.put64(self.map + 8, self.head)
            self.nodes = [2228224 + index * 256 for index in range(6)]
            self.put64(self.head, self.nodes[0])
            self.put64(self.head + 8, self.nodes[-1])
            for index, node in enumerate(self.nodes):
                self.put64(node, self.nodes[index + 1] if index + 1 < len(self.nodes) else self.head)
                name = ('LongFlagValueName' if index == 5 else 'FlagValue') + str(index)
                raw = name.encode()
                if len(raw) < 16:
                    self.write(node + 16, raw + b'\x00' * (16 - len(raw)) + struct.pack('<QQ', len(raw), 15))
                else:
                    address = 3407872
                    self.write(address, raw)
                    self.write(node + 16, struct.pack('<QQQQ', address, 0, len(raw), 31))
                descriptor = 3145728 + index * 256
                self.put64(node + 48, descriptor)
                self.put64(descriptor + 32, self.base_address + 20480 + index * 8)

        def write(self, address, data):
            for start, memory in self.memory.items():
                if start <= address and address + len(data) <= start + len(memory):
                    memory[address - start:address - start + len(data)] = data
                    return
            raise AssertionError('Fixture bounds')

        def put64(self, address, value):
            self.write(address, struct.pack('<Q', value))

        def read(self, address, size):
            self.read_count += 1
            for start, memory in self.memory.items():
                if start <= address and address + size <= start + len(memory):
                    return bytes(memory[address - start:address - start + size])
            return None

        def alive(self):
            return self.running

        def is_data_address(self, address, size=1):
            return self.base_address + 4096 <= address and address + size <= self.base_address + 69632

    class ExternalFixture:

        def __init__(self):
            self.pid = 12345
            self.base_address = 5368709120
            self.image_size = 131072
            self.identity = {'version': EXTERNAL_FIXTURE_PROFILE['version'], 'timestamp': 123, 'image_size': self.image_size}
            self.memory = {self.base_address: bytearray(self.image_size), 2097152: bytearray(2097152)}
            self.cursor = 2162688
            self.descriptors = {}
            self.writes = []
            self.running = True
            self.closed = 0
            self.read_count = 0
            self.protect = 4
            self.denied = False
            self.profile = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
            self.datamodel = self.instance('DataModel', 'Ugc')
            self.workspace = self.instance('Workspace', 'Workspace')
            self.players = self.instance('Players', 'Players')
            self.lighting = self.instance('Lighting', 'Lighting')
            self.camera = self.instance('Camera', 'Camera')
            self.team = self.instance('Team', 'Blue')
            self.other_team = self.instance('Team', 'Red')
            self.fake = self.allocate(768)
            self.visual = self.allocate(3072)
            self.world = self.allocate(768)
            self.set(self.base_address + 4352, self.fake)
            self.set(self.base_address + 4368, self.visual)
            self.set(self.fake + self.offset('FakeDataModel', 'RealDataModel'), self.datamodel)
            self.set(self.datamodel + self.offset('DataModel', 'Workspace'), self.workspace)
            self.set(self.datamodel + self.offset('DataModel', 'GameLoaded'), 1, 'B')
            self.set(self.datamodel + self.offset('DataModel', 'PlaceId'), 1234)
            self.set(self.datamodel + self.offset('DataModel', 'GameId'), 4321)
            self.set(self.workspace + self.offset('Workspace', 'CurrentCamera'), self.camera)
            self.set(self.workspace + self.offset('Workspace', 'World'), self.world)
            self.set(self.world + self.offset('World', 'Gravity'), 196.2, 'f')
            self.write(self.camera + self.offset('Camera', 'Position'), struct.pack('<3f', 0, 0, 10))
            self.write(self.camera + self.offset('Camera', 'Rotation'), struct.pack('<9f', 1, 0, 0, 0, 1, 0, 0, 0, 1))
            self.set(self.camera + self.offset('Camera', 'FieldOfView'), math.radians(70), 'f')
            matrix = (0.1, 0, 0, 0, 0, 0.1, 0, 0, 0, 0, 0.1, 0, 0, 0, 0, 1)
            self.write(self.visual + self.offset('VisualEngine', 'ViewMatrix'), struct.pack('<16f', *matrix))
            self.set(self.lighting + self.offset('Lighting', 'Brightness'), 1, 'f')
            self.set(self.lighting + self.offset('Lighting', 'ClockTime'), 43200000000, 'q')
            self.set(self.lighting + self.offset('Lighting', 'GlobalShadows'), 1, 'B')
            for field in ('Ambient', 'OutdoorAmbient'):
                self.write(self.lighting + self.offset('Lighting', field), struct.pack('<3f', 0.25, 0.25, 0.25))
            self.set(self.lighting + self.offset('Lighting', 'FogEnd'), 1000, 'f')
            self.local, self.local_character, self.local_humanoid, self.local_parts = self.player('LocalUser', -3, self.team, 1)
            self.enemy, self.enemy_character, self.enemy_humanoid, self.enemy_parts = self.player('EnemyUser', 2, self.other_team, 2, True)
            self.friend, self.friend_character, self.friend_humanoid, self.friend_parts = self.player('FriendUser', -1, self.team, 3)
            self.wall = self.part('Wall', (1, 0, 5), (2, 8, 1))
            self.children(self.datamodel, [self.workspace, self.players, self.lighting, self.team, self.other_team])
            self.children(self.workspace, [self.camera, self.local_character, self.enemy_character, self.friend_character, self.wall])
            self.children(self.players, [self.local, self.enemy, self.friend])
            self.set(self.players + self.offset('Player', 'LocalPlayer'), self.local)
            self.set(self.camera + self.offset('Camera', 'CameraSubject'), self.local_humanoid)

        def offset(self, group, field):
            return self.profile['offsets'][group][field]

        def allocate(self, size):
            address = self.cursor
            self.cursor += (size + 7) // 8 * 8
            if self.cursor >= 4194304:
                raise AssertionError('External fixture full')
            return address

        def string(self, value, address=None):
            raw = value.encode('utf-8')
            address = address or self.allocate(32)
            if len(raw) < 16:
                data = raw.ljust(16, b'\x00') + struct.pack('<QQ', len(raw), 15)
            else:
                pointer = self.allocate(len(raw) + 1)
                self.write(pointer, raw + b'\x00')
                data = struct.pack('<QQQQ', pointer, 0, len(raw), max(31, len(raw)))
            self.write(address, data)
            return address

        def instance(self, kind, name):
            address = self.allocate(2048)
            descriptor = self.descriptors.get(kind)
            if descriptor is None:
                descriptor = self.allocate(64)
                self.set(descriptor + self.offset('Instance', 'ClassName'), self.string(kind))
                self.descriptors[kind] = descriptor
            self.set(address + self.offset('Instance', 'ClassDescriptor'), descriptor)
            self.set(address + self.offset('Instance', 'NameContainer'), self.string(name))
            return address

        def children(self, parent, children):
            container = self.allocate(32)
            start = self.allocate(max(16, len(children) * 16))
            self.set(parent + self.offset('Instance', 'ChildrenStart'), container)
            self.set(container, start)
            self.set(container + self.offset('Instance', 'ChildrenEnd'), start + len(children) * 16)
            for index, child in enumerate(children):
                self.set(start + index * 16, child)
                self.set(child + self.offset('Instance', 'Parent'), parent)

        def part(self, name, position, size=(2, 2, 1)):
            address = self.instance('Part', name)
            primitive = self.allocate(768)
            self.set(address + self.offset('BasePart', 'Primitive'), primitive)
            self.write(primitive + self.offset('Primitive', 'Rotation'), struct.pack('<9f', 1, 0, 0, 0, 1, 0, 0, 0, 1))
            self.write(primitive + self.offset('Primitive', 'Position'), struct.pack('<3f', *position))
            self.write(primitive + self.offset('Primitive', 'Size'), struct.pack('<3f', *size))
            self.write(primitive + self.offset('Primitive', 'AssemblyLinearVelocity'), struct.pack('<3f', 2, 0, 0))
            self.set(primitive + self.offset('Primitive', 'Flags'), 8 | 32, 'B')
            self.set(address + self.offset('BasePart', 'Transparency'), 0, 'f')
            return address

        def player(self, name, x, team, user_id, r15=False):
            player = self.instance('Player', name)
            character = self.instance('Model', name)
            humanoid = self.instance('Humanoid', 'Humanoid')
            self.set(player + self.offset('Player', 'ModelInstance'), character)
            self.set(player + self.offset('Player', 'Team'), team)
            self.set(player + self.offset('Player', 'UserId'), user_id)
            self.string(name + ' Display', player + self.offset('Player', 'DisplayName'))
            for field, value in (('Health', 100), ('MaxHealth', 100), ('Walkspeed', 16), ('JumpPower', 50), ('JumpHeight', 7), ('HipHeight', 2)):
                self.set(humanoid + self.offset('Humanoid', field), value, 'f')
            self.set(humanoid + self.offset('Humanoid', 'UseJumpPower'), 1, 'B')
            parts = {'Head': self.part('Head', (x, 2, 0), (1, 1, 1)), 'HumanoidRootPart': self.part('HumanoidRootPart', (x, 0, 0))}
            points = (('UpperTorso', 0, 0.75), ('LowerTorso', 0, -0.25), ('LeftUpperArm', -1, 1), ('LeftLowerArm', -1, 0), ('LeftHand', -1, -0.75), ('RightUpperArm', 1, 1), ('RightLowerArm', 1, 0), ('RightHand', 1, -0.75), ('LeftUpperLeg', -0.5, -1.5), ('LeftLowerLeg', -0.5, -2.25), ('LeftFoot', -0.5, -3), ('RightUpperLeg', 0.5, -1.5), ('RightLowerLeg', 0.5, -2.25), ('RightFoot', 0.5, -3)) if r15 else (('Torso', 0, 0), ('Left Arm', -1.5, 0), ('Right Arm', 1.5, 0), ('Left Leg', -0.5, -2), ('Right Leg', 0.5, -2))
            for part_name, dx, y in points:
                parts[part_name] = self.part(part_name, (x + dx, y, 0), (1, 1, 1))
            self.children(character, [humanoid, *parts.values()])
            return player, character, humanoid, parts

        def write(self, address, data):
            for start, memory in self.memory.items():
                if start <= address and address + len(data) <= start + len(memory):
                    memory[address - start:address - start + len(data)] = data
                    return
            raise AssertionError('External fixture bounds')

        def set(self, address, value, fmt='Q'):
            self.write(address, struct.pack('<' + fmt, value))

        def read(self, address, size):
            self.read_count += 1
            for start, memory in self.memory.items():
                if start <= address and address + size <= start + len(memory):
                    return bytes(memory[address - start:address - start + size])
            return None

        def is_data_address(self, address, size=1):
            return self.base_address + 4096 <= address and address + size <= self.base_address + self.image_size

        def query_region(self, address):
            if 2097152 <= address < 4194304:
                return {'base': 2097152, 'size': 2097152, 'state': 0x1000, 'protect': self.protect, 'type': 0x20000}
            return None

        def write_external(self, address, data):
            if self.denied:
                return False
            self.write(address, data)
            self.writes.append((address, data))
            return True

        def alive(self):
            return self.running

        def close(self):
            self.running = False
            self.closed += 1

    class ExternalFixtureProfiles:

        def __init__(self, profile):
            self.profile = profile
            self.cancel = threading.Event()

        def document(self, version, force=False, background=False):
            if version != self.profile['version']:
                raise ValueError('External version mismatch')
            return copy.deepcopy(self.profile)

        def save(self, profile):
            self.profile = validate_external_profile(profile)

    class ExternalFixtureInput:

        def __init__(self):
            self.keys = set()
            self.moves = []
            self.clicks = 0
            self.pid = 0

        def set_target(self, pid):
            self.pid = pid

        def key_down(self, key):
            return key in self.keys

        def move(self, x, y):
            self.moves.append((x, y))
            return True

        def click(self):
            self.clicks += 1
            return True

    def external_fixture_engine(directory, process=None, config=None):
        process = process or ExternalFixture()
        if config is None:
            config = default_external_settings()
            config['world']['writes'] = False
        config['enabled'] = True
        config['acknowledged'] = True
        controller = ExternalFixtureInput()
        engine = ExternalEngine(directory, config, process_factory=lambda pid: process,
            profiles=ExternalFixtureProfiles(process.profile), controller=controller,
            memory_factory=lambda process, profile: ExternalMemory(process, profile, process.write_external))
        engine.focus(focused=True, pid=process.pid, size=(400, 300), cursor=(200, 150), blocked=False)
        return engine, process, controller

    class ValidationTests(unittest.TestCase):

        def test_integer_overflow_rejected(self):
            for value in ('2147483648', '-2147483649'):
                with self.assertRaises(ValueError):
                    syntax.normalize_flag('DFIntFirst', value)

        def test_log_is_one_byte(self):
            self.assertEqual(syntax.normalize_flag('FLogNetwork', '7')['type'], 'log')
            with self.assertRaises(ValueError):
                syntax.normalize_flag('FLogNetwork', '256')

        def test_nonfinite_rejected(self):
            for value in ('nan', 'inf', '1e40'):
                with self.assertRaises(ValueError):
                    syntax.normalize_flag('FFloatFirst', value)

        def test_duplicate_json_preserved_and_paused(self):
            rows = syntax.parse_flags('{"DFIntFirst":"1","DFIntFirst":"2"}')
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(rows[0]['id'], rows[1]['id'])
            self.assertEqual(syntax.execution_rows(rows), [])

        def test_invalid_import_unchanged(self):
            with tempfile.TemporaryDirectory() as directory:
                app = syntax.Api(directory)
                app.add_flag('DFIntFirst', '1')
                before = copy.deepcopy(app.rows)
                self.assertFalse(app.set_raw_flags('{"DFIntFirst": 2147483648}')['ok'])
                self.assertEqual(app.rows, before)
                app.shutdown()

        def test_corrupt_settings_backed_up(self):
            with tempfile.TemporaryDirectory() as directory:
                (Path(directory) / 'status.json').write_text('broken', encoding='utf-8')
                settings = syntax.Settings(directory)
                self.assertTrue(settings.load_error)
                self.assertTrue(list(Path(directory).glob('status.corrupt-*.json')))
                settings.set('theme', 'forest')
                self.assertEqual(syntax.Settings(directory).get('theme'), 'forest')

    class FeatureModuleTests(unittest.TestCase):

        def test_import_documents_are_bounded(self):
            content = '{"DFIntFirst":"1"}'
            documents = normalize_documents([{'name': 'first.json', 'content': content}], 100)
            self.assertEqual(documents[0]['content'], content)
            for name in ('../first.json', '..\\first.json', 'first.txt'):
                with self.assertRaises(ValueError):
                    normalize_documents([{'name': name, 'content': content}], 100)
            with self.assertRaises(ValueError):
                normalize_documents([{'name': 'first.json', 'content': content * 10}], 100)

        def test_global_settings_edit_backup(self):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'GlobalBasicSettings_13.xml'
                root = ET.Element('roblox')
                item = ET.SubElement(root, 'Item', {'class': 'UserGameSettings'})
                properties = ET.SubElement(item, 'Properties')
                value = ET.SubElement(properties, 'int', {'name': 'QualityLevel'})
                value.text = '1'
                vector = ET.SubElement(properties, 'Vector3', {'name': 'Camera'})
                ET.SubElement(vector, 'X').text = '0'
                path.write_bytes(ET.tostring(root))
                store = GlobalSettingsStore(path)
                self.assertEqual(len(store.snapshot()['items']), 1)
                store.set_value('UserGameSettings', 'QualityLevel', 'int', '002')
                result = store.set_value('UserGameSettings', 'Fullscreen', 'bool', '1', True)
                self.assertEqual({entry['name']: entry['value'] for entry in result['items']}, {'Fullscreen': 'true', 'QualityLevel': '2'})
                store.delete_value('UserGameSettings', 'Fullscreen')
                self.assertTrue(path.with_name('GlobalBasicSettings_13.syntax-backup.xml').is_file())
                parsed = ET.parse(path).getroot()
                self.assertIsNotNone(next((entry for entry in parsed.iter() if entry.tag == 'Vector3'), None))

        def test_external_settings_are_atomic(self):
            with tempfile.TemporaryDirectory() as directory:
                store = ExternalSettings(directory)
                saved = store.update(enabled=True, acknowledged=True, theme='ocean', opacity=4, size=[600, 300])
                self.assertTrue(saved['enabled'])
                self.assertEqual(saved['opacity'], 1.0)
                self.assertEqual(ExternalSettings(directory).read()['theme'], 'ocean')
                store.path.write_text('{', encoding='utf-8')
                self.assertFalse(store.read()['enabled'])

        def test_external_command_uses_child_mode(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, ROOT / 'syntax.py')
                with patch.object(sys, 'platform', 'win32'):
                    command = manager._command()
                self.assertIn('--external-companion', command)
                self.assertIn(str(manager.stop_path), command)

        def test_external_status_accepts_packaged_child_session(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, ROOT / 'syntax.py')
                manager.settings.update(enabled=True, acknowledged=True)
                manager.process = Mock(pid=1234)
                manager.process.poll.return_value = None
                manager.session = 'a' * 32
                atomic_json(manager.settings.path.parent / 'status.json', {'pid': 5678, 'session': manager.session,
                    'created': time.time(), 'state': 'ready', 'message': 'Roblox connected', 'players': 12})
                state = manager.status()
                self.assertEqual(state['state'], 'ready')
                self.assertEqual(state['players'], 12)

        def test_external_status_rejects_other_sessions(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, ROOT / 'syntax.py')
                manager.process = Mock(pid=1234)
                manager.process.poll.return_value = None
                manager.session = 'a' * 32
                atomic_json(manager.settings.path.parent / 'status.json', {'pid': 1234, 'session': 'b' * 32,
                    'created': time.time(), 'state': 'ready', 'players': 12})
                self.assertNotIn('state', manager.status())

        def test_external_status_rejects_stale_sessions(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, ROOT / 'syntax.py')
                manager.process = Mock(pid=1234)
                manager.process.poll.return_value = None
                manager.session = 'a' * 32
                atomic_json(manager.settings.path.parent / 'status.json', {'pid': 5678, 'session': manager.session,
                    'created': time.time() - 6, 'state': 'ready', 'players': 12})
                self.assertNotIn('state', manager.status())

        def test_external_start_rotates_session_tokens(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, ROOT / 'syntax.py')
                manager.session = 'a' * 32
                manager.settings.update(enabled=True, acknowledged=True)
                child = Mock(pid=1234)
                child.poll.return_value = None
                with patch.object(manager, 'supported', return_value=True), patch.object(subprocess, 'Popen', return_value=child) as start:
                    manager.start()
                self.assertNotEqual(manager.session, 'a' * 32)
                self.assertRegex(manager.session, '[a-f0-9]{32}')
                self.assertEqual(start.call_args.kwargs['env']['SYNTAX_EXTERNAL_SESSION'], manager.session)
                manager.shutdown()
                self.assertEqual(manager.session, '')

        def test_external_engine_publishes_session_token(self):
            with tempfile.TemporaryDirectory() as directory:
                engine = ExternalEngine(directory, session='a' * 32)
                engine.tick(1)
                state = config_json((Path(directory) / 'external' / 'status.json').read_bytes())
                self.assertEqual(state['session'], 'a' * 32)
                self.assertEqual(state['pid'], os.getpid())

    class ExternalConsentTests(unittest.TestCase):

        def setUp(self):
            self.directory = tempfile.TemporaryDirectory()
            self.app = Api(self.directory.name)
            self.support = patch.object(self.app.external, 'supported', return_value=True)
            self.support.start()

        def tearDown(self):
            self.support.stop()
            self.app.shutdown()
            self.directory.cleanup()

        def accept(self):
            with patch.object(time, 'monotonic', return_value=100):
                challenge = self.app.begin_external_ack()
            with patch.object(time, 'monotonic', return_value=110):
                result = self.app.confirm_external_ack(challenge['token'])
            self.assertTrue(result['ok'])
            return challenge['token']

        def test_external_defaults_off_without_consent(self):
            state = self.app.external.settings.read()
            self.assertFalse(state['enabled'])
            self.assertFalse(state['acknowledged'])
            self.assertFalse(self.app.settings.get('external_enabled'))

        def test_preferences_cannot_bypass_consent(self):
            before = copy.deepcopy(self.app.settings.data)
            result = self.app.save_preferences(False, False, external_enabled=True)
            self.assertFalse(result['ok'])
            self.assertEqual(self.app.settings.data, before)
            self.assertFalse(self.app.external.settings.read()['enabled'])

        def test_yes_waits_ten_seconds(self):
            with patch.object(time, 'monotonic', return_value=100):
                challenge = self.app.begin_external_ack()
            self.assertEqual(challenge['seconds'], 10)
            for now in (100, 105, 109.999):
                with patch.object(time, 'monotonic', return_value=now):
                    result = self.app.confirm_external_ack(challenge['token'])
                self.assertFalse(result['ok'])
                self.assertGreater(result['remaining'], 0)
                self.assertFalse(self.app.external.settings.read()['acknowledged'])
            with patch.object(time, 'monotonic', return_value=110):
                self.assertTrue(self.app.confirm_external_ack(challenge['token'])['ok'])
            self.assertFalse(self.app.external.settings.read()['enabled'])

        def test_no_cancels_without_accepting(self):
            with patch.object(time, 'monotonic', return_value=100):
                challenge = self.app.begin_external_ack()
            self.assertTrue(self.app.cancel_external_ack(challenge['token'])['ok'])
            with patch.object(time, 'monotonic', return_value=111):
                self.assertFalse(self.app.confirm_external_ack(challenge['token'])['ok'])
            self.assertFalse(ExternalSettings(self.directory.name).read()['acknowledged'])

        def test_new_challenge_invalidates_previous_token(self):
            with patch.object(time, 'monotonic', return_value=100):
                first = self.app.begin_external_ack()
            with patch.object(time, 'monotonic', return_value=105):
                second = self.app.begin_external_ack()
            self.assertNotEqual(first['token'], second['token'])
            self.app.cancel_external_ack(first['token'])
            with patch.object(time, 'monotonic', return_value=110):
                self.assertFalse(self.app.confirm_external_ack(first['token'])['ok'])
                self.assertEqual(self.app.confirm_external_ack(second['token'])['remaining'], 5)
            with patch.object(time, 'monotonic', return_value=115):
                self.assertTrue(self.app.confirm_external_ack(second['token'])['ok'])

        def test_acceptance_persists_across_restarts(self):
            token = self.accept()
            self.assertTrue(self.app.save_preferences(True, True, external_enabled=True)['ok'])
            self.app.shutdown()
            with patch.object(ExternalManager, 'supported', return_value=True):
                reopened = Api(self.directory.name)
            try:
                self.assertTrue(reopened.settings.get('external_enabled'))
                self.assertTrue(reopened.external.settings.read()['acknowledged'])
                self.assertTrue(reopened.external.settings.read()['enabled'])
                with patch.object(reopened.external, 'supported', return_value=True):
                    self.assertTrue(reopened.begin_external_ack()['acknowledged'])
                    self.assertFalse(reopened.confirm_external_ack(token)['ok'])
            finally:
                reopened.shutdown()

        def test_disabling_preserves_acceptance(self):
            self.accept()
            self.assertTrue(self.app.save_preferences(True, True, external_enabled=True)['ok'])
            self.assertTrue(self.app.save_preferences(True, True, external_enabled=False)['ok'])
            saved = ExternalSettings(self.directory.name).read()
            self.assertTrue(saved['acknowledged'])
            self.assertFalse(saved['enabled'])
            self.assertTrue(self.app.begin_external_ack()['acknowledged'])

        def test_failed_acceptance_remains_retryable(self):
            with patch.object(time, 'monotonic', return_value=100):
                token = self.app.begin_external_ack()['token']
            with patch.object(time, 'monotonic', return_value=110), \
                patch.object(self.app.external.settings, 'update', side_effect=OSError('Read only')):
                self.assertFalse(self.app.confirm_external_ack(token)['ok'])
            self.assertFalse(self.app.external.settings.read()['acknowledged'])
            with patch.object(time, 'monotonic', return_value=110):
                self.assertTrue(self.app.confirm_external_ack(token)['ok'])

        def test_legacy_enabled_settings_require_consent(self):
            atomic_json(self.app.settings.path, {'external_enabled': True})
            atomic_json(self.app.external.settings.path, {'enabled': True})
            self.app.shutdown()
            with patch.object(ExternalManager, 'supported', return_value=True):
                reopened = Api(self.directory.name)
            try:
                self.assertFalse(reopened.settings.get('external_enabled'))
                self.assertFalse(reopened.external.settings.read()['enabled'])
                with patch.object(subprocess, 'Popen') as spawn:
                    reopened.external.start_if_enabled()
                    spawn.assert_not_called()
            finally:
                reopened.shutdown()

        def test_unvalidated_consent_cannot_start_companion(self):
            for acknowledged in ('true', 1, None):
                atomic_json(self.app.external.settings.path, {'enabled': True, 'acknowledged': acknowledged})
                self.assertFalse(self.app.external.settings.read()['acknowledged'])
                with self.assertRaises(RuntimeError):
                    self.app.external.configure(True)
                with patch.object(subprocess, 'Popen') as spawn:
                    self.app.external.start()
                    spawn.assert_not_called()

        def test_invalid_tokens_and_preferences_are_rejected(self):
            for token in ('', 'unknown', None, True, [], {}):
                self.assertFalse(self.app.confirm_external_ack(token)['ok'])
            for enabled in ('true', 'false', 1, []):
                self.assertFalse(self.app.save_preferences(True, True, external_enabled=enabled)['ok'])

        def test_closed_and_unsupported_clients_cannot_accept(self):
            with patch.object(time, 'monotonic', return_value=100):
                token = self.app.begin_external_ack()['token']
            with patch.object(self.app.external, 'supported', return_value=False):
                self.assertFalse(self.app.begin_external_ack()['ok'])
                self.assertFalse(self.app.confirm_external_ack(token)['ok'])
            self.app.shutdown()
            self.assertFalse(self.app.begin_external_ack()['ok'])
            self.assertFalse(self.app.confirm_external_ack(token)['ok'])

        def test_consent_methods_are_on_main_bridge(self):
            bridge = UiBridge(self.app)
            for name in ('begin_external_ack', 'confirm_external_ack', 'cancel_external_ack'):
                self.assertTrue(callable(getattr(bridge, name)))
            self.assertFalse(hasattr(bridge, 'external'))

        def test_failed_disable_restores_previous_preference(self):
            with patch.object(self.app.external, 'configure', side_effect=OSError('Read only')):
                self.assertFalse(self.app.save_preferences(True, True, external_enabled=False)['ok'])
            self.assertFalse(self.app.settings.get('external_enabled'))

        def test_companion_rejects_unacknowledged_startup(self):
            atomic_json(self.app.external.settings.path, {'enabled': True, 'world': {'writes': False}})
            with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'external_windows_api') as native:
                self.assertEqual(run_external(self.directory.name), 0)
                native.assert_not_called()
            self.assertFalse(self.app.external.settings.read()['world']['writes'])

    class ExternalProfileTests(unittest.TestCase):

        def header(self, profile=None):
            profile = profile or EXTERNAL_FIXTURE_PROFILE
            lines = [profile['version'], 'namespace Offsets {']
            for group, fields in profile['offsets'].items():
                lines.append('namespace ' + group + '{')
                lines.extend(f'inline constexpr uintptr_t {field}=0x{value:X};' for field, value in fields.items())
                lines.append('}')
            lines.append('}')
            return '\n'.join(lines)

        def test_header_and_json_agree(self):
            expected = validate_external_profile(EXTERNAL_FIXTURE_PROFILE)
            self.assertEqual(parse_external_profile(self.header()), expected)
            self.assertEqual(parse_external_profile(json.dumps(EXTERNAL_FIXTURE_PROFILE)), expected)

        def test_commented_required_offsets_are_rejected(self):
            declaration = 'inline constexpr uintptr_t ModelInstance=0x2A0;'
            for replacement in ('// ' + declaration, '/*' + declaration + '*/'):
                with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, 'Incomplete external profile'):
                    parse_external_profile(self.header().replace(declaration, replacement))

        def test_commented_namespaces_do_not_conflict(self):
            declaration = 'namespace Player{uintptr_t Team=0x123;}'
            for suffix in ('// ' + declaration, '/*' + declaration + '*/'):
                self.assertEqual(parse_external_profile(self.header() + '\n' + suffix),
                    validate_external_profile(EXTERNAL_FIXTURE_PROFILE))

        def test_comment_version_metadata_remains_supported(self):
            header = self.header().replace(EXTERNAL_FIXTURE_PROFILE['version'], '// ' + EXTERNAL_FIXTURE_PROFILE['version'])
            self.assertEqual(parse_external_profile(header), validate_external_profile(EXTERNAL_FIXTURE_PROFILE))

        def test_version_and_layout_are_required(self):
            for mutate in (lambda value: value.update(version=''),
                lambda value: value['offsets']['Player'].pop('ModelInstance'),
                lambda value: value['offsets']['Instance'].pop('NameContainer'),
                lambda value: value['offsets']['Instance'].update(ChildrenEnd=7),
                lambda value: value['offsets']['FakeDataModel'].update(Pointer=True)):
                profile = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
                mutate(profile)
                with self.assertRaises(ValueError):
                    validate_external_profile(profile)

        def test_conflicts_and_multiple_versions_rejected(self):
            for content in (self.header() + '\nversion-0123456789abcdef',
                self.header() + '\nnamespace Player{uintptr_t Team=0x123;}',
                self.header().replace('0x2E0', '0x99999999999999999')):
                with self.assertRaises(ValueError):
                    parse_external_profile(content)

        def test_unknown_fields_are_not_executable(self):
            profile = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
            profile['command'] = 'untrusted'
            profile['offsets']['Player']['Command'] = 123
            validated = validate_external_profile(profile)
            self.assertNotIn('command', validated)
            self.assertNotIn('Command', validated['offsets']['Player'])

        def test_store_uses_validated_session_cache(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=requests.ConnectionError('offline'))
                store = ExternalProfileStore(directory, get=get)
                path = store.save(EXTERNAL_FIXTURE_PROFILE)
                self.assertTrue(path.is_file())
                profile = store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(profile, validate_external_profile(EXTERNAL_FIXTURE_PROFILE))
                self.assertEqual(get.call_count, 1)
                profile['offsets']['Player']['Team'] = 0
                self.assertNotEqual(profile, store.document(EXTERNAL_FIXTURE_PROFILE['version']))
                self.assertEqual(get.call_count, 1)

        def test_stale_download_cannot_attach(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(return_value=Response(self.header()))
                store = ExternalProfileStore(directory, get=get)
                with self.assertRaises(ValueError):
                    store.document('version-0123456789abcdef')
                with self.assertRaises(ValueError):
                    store.document('version-0123456789abcdef')
                self.assertEqual(get.call_count, 1)
                self.assertEqual(store.document(EXTERNAL_FIXTURE_PROFILE['version'])['version'], EXTERNAL_FIXTURE_PROFILE['version'])

        def test_detected_version_header_is_downloaded_automatically(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(return_value=Response(self.header()))
                store = ExternalProfileStore(directory, get=get)
                profile = store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(profile, validate_external_profile(EXTERNAL_FIXTURE_PROFILE))
                self.assertEqual(get.call_args.args[0], EXTERNAL_OFFSET_URL)
                self.assertEqual(EXTERNAL_OFFSET_URL, 'https://vacapi.blockyai.codes/offsets.hpp')
                self.assertTrue((store.directory / (profile['version'] + '.json')).is_file())
                self.assertEqual(store.document(profile['version']), profile)
                self.assertEqual(get.call_count, 1)

        def test_installed_version_is_selected_without_fetching_latest(self):
            latest = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
            latest['version'] = 'version-0123456789abcdef'
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response(self.header()), Response(self.header(latest))))
                store = ExternalProfileStore(directory, get=get)
                profile = store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(profile['version'], EXTERNAL_FIXTURE_PROFILE['version'])
                get.assert_called_once()
                self.assertEqual(get.call_args.args[0], EXTERNAL_OFFSET_URL)

        def test_failed_version_download_never_fetches_latest(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(requests.ConnectionError('archive offline'), Response(self.header())))
                store = ExternalProfileStore(directory, get=get)
                with self.assertRaises(requests.ConnectionError):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(get.call_args_list[0].args[0], EXTERNAL_OFFSET_URL)
                self.assertEqual(get.call_count, 1)
                self.assertEqual(store.cached, {})

        def test_invalid_version_header_never_fetches_latest(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response('invalid'), Response(self.header())))
                store = ExternalProfileStore(directory, get=get)
                with self.assertRaises(ValueError):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(get.call_count, 1)

        def test_wrong_latest_cannot_replace_detected_version(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(requests.ConnectionError('primary offline'), Response(self.header())))
                store = ExternalProfileStore(directory, get=get)
                with self.assertRaises(requests.ConnectionError):
                    store.document('version-0123456789abcdef')
                self.assertEqual(store.cached, {})
                self.assertEqual(get.call_count, 1)

        def test_force_refresh_retries_failed_cooldown(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(requests.ConnectionError('offline'), Response(self.header())))
                store = ExternalProfileStore(directory, get=get)
                with patch.object(time, 'monotonic', return_value=100):
                    with self.assertRaises(requests.ConnectionError):
                        store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                    self.assertEqual(store.document(EXTERNAL_FIXTURE_PROFILE['version'], force=True),
                        validate_external_profile(EXTERNAL_FIXTURE_PROFILE))
                self.assertEqual(get.call_count, 2)
                self.assertEqual(store.failures, {})

        def test_cancelled_profile_skips_downloads(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock()
                store = ExternalProfileStore(directory, get=get)
                store.cancel.set()
                with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                get.assert_not_called()

        def test_cancelled_profile_does_not_return_cached_offsets(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock()
                store = ExternalProfileStore(directory, get=get)
                store.save(EXTERNAL_FIXTURE_PROFILE)
                store.cancel.set()
                with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                get.assert_not_called()

        def test_cancelled_profile_does_not_return_a_warm_cache(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(return_value=Response(self.header()))
                store = ExternalProfileStore(directory, get=get)
                store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                get.reset_mock()
                store.cancel.set()
                with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                get.assert_not_called()

        def test_missing_version_reports_the_requested_version(self):
            response = requests.Response()
            response.status_code = 404
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(requests.HTTPError(response=response), Response(self.header())))
                store = ExternalProfileStore(directory, get=get)
                with self.assertRaisesRegex(ValueError, 'Offsets unavailable for Roblox version-0123456789abcdef'):
                    store.document('version-0123456789abcdef')
                self.assertEqual(store.cached, {})
                self.assertFalse(store.directory.exists())

        def test_uncached_offline_client_has_no_fixed_fallback(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=requests.ConnectionError('offline'))
                store = ExternalProfileStore(directory, get=get)
                with self.assertRaises(requests.ConnectionError):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(store.cached, {})
                self.assertFalse(store.directory.exists())
                with self.assertRaises(requests.ConnectionError):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                self.assertEqual(get.call_count, 1)

        def test_local_profile_is_not_an_automatic_fallback(self):
            profile = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
            profile['source'] = 'local'
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=requests.ConnectionError('offline'))
                store = ExternalProfileStore(directory, get=get)
                store.save(profile)
                with self.assertRaises(requests.ConnectionError):
                    store.document(profile['version'])
                with self.assertRaises(requests.ConnectionError):
                    ExternalProfileStore(directory, get=get).document(profile['version'])

        def test_header_refreshes_after_thirty_seconds(self):
            changed = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
            changed['offsets']['Player']['Team'] += 8
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response(self.header()), Response(self.header(changed))))
                store = ExternalProfileStore(directory, get=get)
                with patch.object(time, 'monotonic', return_value=100):
                    first = store.document(changed['version'])
                with patch.object(time, 'monotonic', return_value=129.999):
                    self.assertEqual(store.document(changed['version']), first)
                with patch.object(time, 'monotonic', return_value=130):
                    self.assertEqual(store.document(changed['version']), validate_external_profile(changed))
                self.assertEqual(get.call_count, 2)

        def test_new_client_versions_are_not_fixed(self):
            changed = copy.deepcopy(EXTERNAL_FIXTURE_PROFILE)
            changed['version'] = 'version-0123456789abcdef'
            changed['offsets']['Instance']['ChildrenEnd'] = 16
            changed['offsets']['Instance']['NameContainer'] += 8
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response(self.header()), Response(self.header(changed))))
                store = ExternalProfileStore(directory, get=get)
                with patch.object(time, 'monotonic', return_value=100):
                    store.document(EXTERNAL_FIXTURE_PROFILE['version'])
                    self.assertEqual(store.document(changed['version']), validate_external_profile(changed))
                self.assertEqual(get.call_count, 2)

        def test_preferences_are_deep_and_strict(self):
            original = default_external_settings()
            changed = ExternalSettings._validated({'enabled': 'false', 'world': {'writes': 'yes'},
                'aim': {'fov': math.nan, 'smooth_x': 999}, 'esp': {'color': [300, -3, 42, 240]}})
            self.assertFalse(changed['enabled'])
            self.assertTrue(changed['world']['writes'])
            self.assertEqual(changed['aim']['fov'], original['aim']['fov'])
            self.assertEqual(changed['aim']['smooth_x'], 100)
            self.assertEqual(changed['esp']['color'], [255, 0, 42, 240])
            changed['esp']['color'][0] = 0
            self.assertEqual(EXTERNAL_DEFAULTS['esp']['color'][0], 176)

        def test_preference_writers_merge_nested_changes(self):
            with tempfile.TemporaryDirectory() as directory:
                first, second = ExternalSettings(directory), ExternalSettings(directory)
                barrier = threading.Barrier(2)
                errors = []

                def save(store, field, value):
                    try:
                        barrier.wait(timeout=2)
                        store.update(esp={field: value})
                    except Exception as error:
                        errors.append(error)
                threads = [threading.Thread(target=save, args=(first, 'names', False)), threading.Thread(target=save, args=(second, 'tracers', True))]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=4)
                self.assertEqual(errors, [])
                self.assertFalse(first.read()['esp']['names'])
                self.assertTrue(first.read()['esp']['tracers'])

        def test_ignored_ids_are_bounded(self):
            values = [-1, True, 0, 1, 1, *range(2, 300)]
            validated = ExternalSettings._validated({'ignored': values})
            self.assertEqual(len(validated['ignored']), 128)
            self.assertEqual(validated['ignored'][:2], [1, 2])

    class ExternalUiTests(unittest.TestCase):

        def test_defaults_keep_capture_optional(self):
            self.assertFalse(default_external_settings()['stream_proof'])
            self.assertEqual(default_external_settings()['background_opacity'], 0.5)
            with tempfile.TemporaryDirectory() as directory:
                self.assertFalse(Settings(directory).get('stream_proof'))

        def test_interface_rejects_invalid_requests(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                for events in ({}, False, 'input', [1], [{'type': 'unknown'}], [{'type': 'move', 'x': math.inf}],
                    [{'type': 'down', 'button': 9}], [{'type': 'key', 'key': 256}], [{'type': 'move', 'x': 40000}]):
                    with self.assertRaises(ValueError):
                        channel.request(events=events)
                self.assertFalse(channel.directory.exists())

        def test_interface_frames_share_native_pixels(self):
            from PIL import Image
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.request()
                image = Image.new('RGBA', (80, 60), (0, 0, 0, 128))
                channel.publish(image, 1)
                result = channel.request()
                with Image.open(io.BytesIO(base64.b64decode(result['frame']))) as decoded:
                    self.assertEqual(decoded.tobytes(), image.tobytes())
                self.assertEqual((result['width'], result['height']), (80, 60))
                stamp = (channel.directory / 'frame.png').stat().st_mtime_ns
                channel.publish(image, 2)
                self.assertEqual((channel.directory / 'frame.png').stat().st_mtime_ns, stamp)
                self.assertIsNone(channel.request(result['revision'])['frame'])

        def test_interface_resize_changes_frame_revision(self):
            from PIL import Image
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.request()
                channel.publish(Image.new('RGBA', (80, 60), (0, 0, 0, 128)), 1)
                first = channel.request()
                channel.publish(Image.new('RGBA', (60, 80), (0, 0, 0, 128)), 2)
                second = channel.request(first['revision'])
                self.assertNotEqual(first['revision'], second['revision'])
                with Image.open(io.BytesIO(base64.b64decode(second['frame']))) as image:
                    self.assertEqual(image.size, (60, 80))

        def player_interface(self):
            interface = object.__new__(ExternalInterface)
            interface.dpg = MagicMock()
            interface.engine = Mock()
            interface.config = default_external_settings()
            interface.player_signature = None
            interface.player_values = {}
            return interface

        def test_player_values_preserve_table(self):
            interface = self.player_interface()
            entity = {'id': 1, 'display': 'First', 'team_name': 'Blue', 'health': 100,
                'distance': 20, 'ignored': False}
            state = {'entities': [entity]}
            interface._players(state)
            interface.dpg.reset_mock()
            entity.update(health=75, distance=23)
            interface._players(state)
            interface.dpg.delete_item.assert_not_called()
            interface.dpg.table.assert_not_called()
            interface.dpg.set_value.assert_any_call('player_value_1_health', '75')
            interface.dpg.set_value.assert_any_call('player_value_1_distance', '23')
            calls = [call.args for call in interface.dpg.set_value.call_args_list if call.args[0].startswith('player_value_')]
            self.assertEqual(len(calls), 2)

        def test_player_names_and_selection_update_inline(self):
            interface = self.player_interface()
            entity = {'id': 1, 'display': 'First', 'name': 'first', 'team_name': 'Blue', 'health': 100,
                'max_health': 100, 'distance': 20, 'ignored': False, 'user_id': 1}
            state = {'entities': [entity]}
            interface._players(state)
            interface.dpg.reset_mock()
            entity.update(display='Renamed', team_name='Red')
            state['selected'] = 1
            interface._players(state)
            interface.dpg.delete_item.assert_not_called()
            interface.dpg.configure_item.assert_any_call('player_value_1_selected', label='Renamed')
            interface.dpg.set_value.assert_any_call('player_value_1_team', 'Red')
            interface.dpg.set_value.assert_any_call('player_value_1_selected', True)
            self.assertIs(interface.selected_entity, entity)

        def test_player_join_and_leave_rebuild_structure(self):
            interface = self.player_interface()
            entity = {'id': 1, 'display': 'First', 'team_name': 'Blue', 'health': 100,
                'distance': 20, 'ignored': False}
            state = {'entities': [entity]}
            interface._players(state)
            interface.dpg.reset_mock()
            state['entities'].append({**entity, 'id': 2})
            interface._players(state)
            interface.dpg.delete_item.assert_called_once_with('player_rows', children_only=True)
            self.assertEqual(interface.player_signature, (1, 2))
            interface.dpg.reset_mock()
            state['entities'].pop(0)
            interface._players(state)
            interface.dpg.delete_item.assert_called_once_with('player_rows', children_only=True)
            self.assertEqual(interface.player_signature, (2,))

        def test_hidden_interface_stops_frame_encoding(self):
            from PIL import Image
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.request(active=False)
                with patch.object(Image.Image, 'save') as save:
                    channel.publish(Image.new('RGBA', (80, 60)), 1)
                    save.assert_not_called()

        def test_interface_rejects_other_sessions(self):
            from PIL import Image
            with tempfile.TemporaryDirectory() as directory:
                first = ExternalUiChannel(directory, 'a' * 32)
                first.request(events=[{'type': 'move', 'x': 10, 'y': 10}])
                first.publish(Image.new('RGBA', (80, 60)), 1)
                second = ExternalUiChannel(directory, 'b' * 32)
                self.assertIsNone(second.request()['frame'])
                self.assertEqual(second.events(), [])

        def test_remote_click_keeps_press_release_order(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.request(events=[{'type': 'down', 'button': 0, 'x': 20, 'y': 30},
                    {'type': 'up', 'button': 0, 'x': 20, 'y': 30}])
                native = types.SimpleNamespace(user=Mock())
                interface = types.SimpleNamespace(capture=None)
                channel.apply(native, 10, interface, (80, 60))
                self.assertEqual(channel.buttons, 0)
                channel.apply(native, 10, interface, (80, 60))
                self.assertEqual(channel.buttons, 1)
                self.assertEqual(len(channel.pending), 1)
                channel.apply(native, 10, interface, (80, 60))
                self.assertEqual(channel.buttons, 0)
                messages = [call.args[1] for call in native.user.SendMessageW.call_args_list]
                self.assertEqual(messages, [0x200, 0x200, 0x201, 0x200, 0x202])

        def test_remote_cancel_releases_buttons(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.buttons = 3
                channel.request(events=[{'type': 'cancel'}])
                native = types.SimpleNamespace(user=Mock())
                channel.apply(native, 10, types.SimpleNamespace(capture=None), (80, 60))
                self.assertEqual(channel.buttons, 0)
                self.assertEqual(native.user.SendMessageW.call_count, 2)

        def test_interface_queue_is_bounded(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                for index in range(128):
                    channel.request(events=[{'type': 'move', 'x': index}])
                with self.assertRaises(ValueError):
                    channel.request(events=[{'type': 'cancel'}])
                self.assertEqual(len(channel.events()), 128)

        def test_tab_viewport_preserves_native_text_size(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.request(viewport=[900, 650])
                self.assertEqual(channel.viewport_size((1920, 1080)), (900, 650))
                for viewport in ([0, 0], [900, True], [900, 99999], 'display'):
                    with self.assertRaises(ValueError):
                        channel.request(viewport=viewport)

        def test_interface_frames_do_not_accumulate(self):
            import gc
            import tracemalloc
            from PIL import Image
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.request()
                image = Image.new('RGBA', (80, 60), (0, 0, 0, 128))
                channel.publish(image, 1)
                tracemalloc.start()
                try:
                    for index in range(200):
                        channel.publish(image, index + 2)
                        channel.request()
                    gc.collect()
                    current, peak = tracemalloc.get_traced_memory()
                    self.assertLess(current, 2 * 1024 * 1024)
                    self.assertLess(peak, 8 * 1024 * 1024)
                    self.assertEqual(len(list(channel.directory.glob('frame*'))), 2)
                finally:
                    tracemalloc.stop()

        def test_capture_affinity_uses_current_process(self):
            user = Mock()

            def owner(window, pointer):
                ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD)).contents.value = os.getpid()
                return 1
            user.GetWindowThreadProcessId.side_effect = owner
            user.SetWindowDisplayAffinity.return_value = True
            with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'windows_api', return_value=(user, Mock())):
                self.assertTrue(set_capture_protection(10, True))
                self.assertTrue(set_capture_protection(10, False))
            self.assertEqual([call.args for call in user.SetWindowDisplayAffinity.call_args_list], [(10, 0x11), (10, 0)])

        def test_capture_preference_persists_across_interfaces(self):
            with tempfile.TemporaryDirectory() as directory:
                app = Api(directory)
                try:
                    with patch.object(syntax, 'protect_process_windows', return_value=True):
                        self.assertTrue(app.save_preferences(True, True, stream_proof=True)['ok'])
                        self.assertTrue(Settings(directory).get('stream_proof'))
                        self.assertTrue(app.external.settings.read()['stream_proof'])
                        self.assertTrue(app.get_state()['settings']['stream_proof'])
                        self.assertTrue(app.save_preferences(True, True, stream_proof=False)['ok'])
                finally:
                    app.shutdown()

        def test_capture_failure_does_not_claim_enabled(self):
            with tempfile.TemporaryDirectory() as directory:
                app = Api(directory)
                try:
                    with patch.object(syntax, 'protect_process_windows', return_value=False):
                        self.assertFalse(app.save_preferences(True, True, stream_proof=True)['ok'])
                    self.assertFalse(app.settings.get('stream_proof'))
                    self.assertFalse(app.external.settings.read()['stream_proof'])
                finally:
                    app.shutdown()

        def test_capture_save_failure_rolls_back(self):
            with tempfile.TemporaryDirectory() as directory:
                app = Api(directory)
                try:
                    with patch.object(syntax, 'protect_process_windows', return_value=True), \
                        patch.object(app.settings, 'set_many', side_effect=OSError('Write failed')):
                        self.assertFalse(app.save_preferences(True, True, stream_proof=True)['ok'])
                    self.assertFalse(app.desktop.stream_proof)
                    self.assertFalse(app.external.settings.read()['stream_proof'])
                finally:
                    app.shutdown()

        def test_black_background_is_screen_relative(self):
            config = default_external_settings()
            image, area = render_external_desktop({'state': 'waiting'}, config, (0, 0, 80, 60), None, (0, 0), True)
            self.assertEqual(area, (0, 0, 80, 60))
            self.assertEqual(image.getpixel((79, 59)), (0, 0, 0, 128))
            image, area = render_external_desktop({'state': 'waiting'}, config, area, None, (0, 0), False)
            self.assertIsNone(image)

        def test_unchanged_external_settings_skip_disk_write(self):
            with tempfile.TemporaryDirectory() as directory:
                store = ExternalSettings(directory)
                store.update(theme='purple')
                stamp = store.path.stat().st_mtime_ns
                with patch.object(syntax.os, 'fsync') as sync:
                    store.update(theme='purple')
                    sync.assert_not_called()
                self.assertEqual(store.path.stat().st_mtime_ns, stamp)

        def test_html_view_does_not_request_pixels(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, __file__)
                manager.settings.update(enabled=True, acknowledged=True)
                manager.process = Mock()
                manager.process.poll.return_value = None
                manager.channel = ExternalUiChannel(directory, 'a' * 32)
                first = manager.view()
                self.assertTrue(first['ok'])
                self.assertTrue(manager.channel.inspecting())
                self.assertFalse(manager.channel.wanted())
                self.assertIsNone(manager.view(first['revision'])['data'])
                self.assertFalse((manager.channel.directory / 'frame.png').exists())
                manager.view(active=False)
                self.assertFalse(manager.channel.inspecting())

        def test_html_settings_validate_and_share_values(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, __file__)
                manager.settings.update(enabled=True, acknowledged=True)
                manager.set_setting('aim.fov', 220)
                manager.set_setting('esp.names', False)
                self.assertEqual(ExternalSettings(directory).read()['aim']['fov'], 220)
                self.assertFalse(manager.view()['data']['settings']['esp']['names'])
                for field, value in (('enabled', True), ('aim.fov', math.nan), ('esp.names', 'false'), ('aim.mode', 'unknown')):
                    with self.assertRaises(ValueError):
                        manager.set_setting(field, value)

        def test_html_commands_keep_order_and_session(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                channel.send_command('select', {'id': 1234})
                channel.send_command('menu', {'visible': False})
                self.assertEqual(channel.commands(), [('select', {'id': 1234}), ('menu', {'visible': False})])
                channel.send_command('inspect', {'address': 65536})
                self.assertEqual(ExternalUiChannel(directory, 'b' * 32).commands(), [])
                for action, values in (('execute', {}), ('menu', {'visible': 'yes'}), ('property', {'address': 65536, 'field': 'unknown', 'value': 1})):
                    with self.assertRaises(ValueError):
                        validate_external_action(action, values)

        def test_html_commands_keep_order_with_coarse_clock(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                identifiers = [types.SimpleNamespace(hex=value * 32) for value in ('f', '0')]
                with patch.object(time, 'monotonic_ns', return_value=1000), patch.object(uuid, 'uuid4', side_effect=identifiers):
                    channel.send_command('select', {'id': 1234})
                    channel.send_command('menu', {'visible': False})
                self.assertEqual(channel.commands(), [('select', {'id': 1234}), ('menu', {'visible': False})])

        def test_html_live_state_has_players_and_explorer(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                snapshot = {'state': 'ready', 'entities': [{'id': value, 'display': 'Player', 'parts': {}} for value in range(3)],
                    'explorer': {**empty_external_explorer(), 'items': [{'address': 65536, 'name': 'Workspace'}]}}
                channel.publish_state(snapshot, True, 1)
                self.assertEqual(len(channel.state()['players']), 3)
                self.assertTrue(channel.state()['menu_open'])
                self.assertTrue(channel.state()['explorer']['items'])
                self.assertNotIn('parts', channel.state()['players'][0])

        def test_unchanged_live_state_checks_stay_throttled(self):
            with tempfile.TemporaryDirectory() as directory:
                channel = ExternalUiChannel(directory, 'a' * 32)
                snapshot = {'state': 'waiting', 'entities': ()}
                channel.publish_state(snapshot, True, 0)
                with patch.object(json, 'dumps', wraps=json.dumps) as encode:
                    channel.publish_state(snapshot, True, 0.25)
                    for index in range(1, 25):
                        channel.publish_state(snapshot, True, 0.25 + index / 100)
                    self.assertEqual(encode.call_count, 1)
                self.assertEqual(channel.state_at, 0)
                channel.publish_state(snapshot, True, 1)
                self.assertEqual(channel.state_at, 1)

        def test_slider_changes_save_in_batches(self):
            with tempfile.TemporaryDirectory() as directory:
                interface = object.__new__(ExternalInterface)
                interface.store = ExternalSettings(directory)
                interface.config = default_external_settings()
                interface.engine = Mock()
                interface.pending_values = {}
                interface.pending_at = 0
                for value in range(40, 90):
                    interface.change('world.speed', value)
                self.assertEqual(interface.config['world']['speed'], 89)
                self.assertFalse(interface.store.path.exists())
                with patch.object(interface.store, 'update', wraps=interface.store.update) as save:
                    interface.flush(force=True)
                    save.assert_called_once_with(world={'speed': 89})
                self.assertEqual(interface.store.read()['world']['speed'], 89)

        def test_all_menu_controls_persist_together(self):
            with tempfile.TemporaryDirectory() as directory:
                interface = object.__new__(ExternalInterface)
                interface.store = ExternalSettings(directory)
                interface.config = default_external_settings()
                interface.engine = Mock()
                interface.dpg = Mock()
                interface.themes = {name: index for index, name in enumerate(EXTERNAL_COLORS)}
                interface.pending_values = {}
                interface.pending_at = 0
                count = 0
                for group in external_ui_schema():
                    for control in group['controls']:
                        field = control['field']
                        value = interface.value(field)
                        if type(value) is bool:
                            value = not value
                        elif field in EXTERNAL_CHOICES:
                            value = next(choice for choice in EXTERNAL_CHOICES[field] if choice != value)
                        elif field == 'esp.color':
                            value = [12, 34, 56, 78]
                        else:
                            low, high = EXTERNAL_RANGES[field]
                            value = type(value)(high if value == low else low)
                        interface.change(field, value)
                        count += 1
                interface.flush(force=True)
                self.assertEqual(count, 75)
                self.assertEqual(ExternalSettings(directory).read(), interface.config)
                self.assertFalse(interface.pending_values)

        def test_key_capture_completion_requests_redraw(self):
            for key in (117, 27, 0):
                with self.subTest(key=key):
                    interface = object.__new__(ExternalInterface)
                    interface.config = default_external_settings()
                    interface.dpg = Mock()
                    interface.save = Mock()
                    interface.controls = {'menu_key': 'binding_menu_key'}
                    interface.capture = {'field': 'menu_key', 'label': 'Menu shortcut', 'started': 0, 'released': True}
                    controller = types.SimpleNamespace(key_down=lambda value: value == key)
                    with patch.object(time, 'monotonic', return_value=10):
                        self.assertTrue(interface.poll_keys(controller))
                    self.assertIsNone(interface.capture)
                    interface.dpg.configure_item.assert_called_once()
                    if key == 117:
                        interface.save.assert_called_once_with('menu_key', 117)
                    else:
                        interface.save.assert_not_called()
                    self.assertFalse(interface.poll_keys(controller))

        def test_slider_sync_preserves_pending_edits(self):
            interface = object.__new__(ExternalInterface)
            interface.config = default_external_settings()
            interface.engine = Mock()
            interface.dpg = Mock()
            interface.controls = {}
            interface.snapshot = {}
            interface.selected_entity = None
            interface.pending_values = {}
            interface.pending_at = 0
            interface.change('world.speed', 80)
            interface.sync(default_external_settings())
            self.assertEqual(interface.config['world']['speed'], 80)

        def test_background_reuses_unchanged_pixels(self):
            backdrop = object.__new__(ExternalBackdrop)
            backdrop.clip = Mock()
            backdrop.frame_key = None
            backdrop.visible = False
            backdrop.handle = 10
            backdrop.native = types.SimpleNamespace(user=Mock())
            backdrop.draw = Mock(side_effect=lambda *args, **kwargs: setattr(backdrop, 'visible', True))
            rectangle = (0, 0, 80, 60)
            backdrop.update(True, rectangle, 0.5)
            image, area, alpha = backdrop.draw.call_args.args
            self.assertEqual(image.getpixel((79, 59)), (0, 0, 0, 255))
            self.assertEqual((area, alpha), (rectangle, 0.5))
            for index in range(60):
                backdrop.update(True, rectangle, 0.5)
            backdrop.draw.assert_called_once()
            with patch.object(syntax, 'show_window'):
                backdrop.update(False, rectangle, 0.5)
            self.assertFalse(backdrop.visible)
            backdrop.update(True, rectangle, 0.5)
            backdrop.draw.assert_called_once()
            self.assertTrue(backdrop.visible)

        def test_background_stays_behind_menu(self):
            backdrop = object.__new__(ExternalBackdrop)
            backdrop.clip = Mock()
            backdrop.frame_key = None
            backdrop.visible = False
            backdrop.handle = 10
            backdrop.native = types.SimpleNamespace(user=Mock())
            backdrop.draw = Mock(side_effect=lambda *args, **kwargs: setattr(backdrop, 'visible', True))
            rectangle = (0, 0, 80, 60)
            backdrop.update(True, rectangle, 0.5, after=20)
            self.assertEqual(backdrop.draw.call_args.kwargs, {'after': 20})
            with patch.object(syntax, 'show_window'):
                backdrop.update(False, rectangle, 0.5, after=20)
            backdrop.update(True, rectangle, 0.5, after=20)
            self.assertEqual(backdrop.native.user.SetWindowPos.call_args.args[1], 20)

        def test_idle_menu_keeps_existing_widgets(self):
            interface = object.__new__(ExternalInterface)
            interface.dpg = Mock()
            interface.dpg.get_value.return_value = 1
            interface.dpg.get_alias_id.side_effect = lambda tag: {'external_players': 2, 'external_explorer': 3}[tag]
            interface.header_signature = None
            interface.live_signature = None
            interface.config = default_external_settings()
            interface._players = Mock()
            interface._explorer = Mock()
            snapshot = {'state': 'waiting', 'entities': ()}
            self.assertTrue(interface.update(snapshot))
            interface.dpg.reset_mock()
            interface._players.reset_mock()
            interface._explorer.reset_mock()
            for unused in range(30):
                self.assertFalse(interface.update(dict(snapshot)))
            interface.dpg.set_value.assert_not_called()
            interface.dpg.configure_item.assert_not_called()
            interface._players.assert_not_called()
            interface._explorer.assert_not_called()

    class ExternalGeometryTests(unittest.TestCase):

        def setUp(self):
            self.matrix = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
            self.part = {'position': (0, 0, 0), 'rotation': (1, 0, 0, 0, 1, 0, 0, 0, 1), 'size': (2, 2, 2)}

        def test_projection_respects_viewport(self):
            self.assertEqual(ExternalGeometry.project(self.matrix, (0, 0, 0), (400, 300)), (200, 150))
            self.assertIsNone(ExternalGeometry.project(self.matrix, (2, 0, 0), (400, 300)))
            self.assertIsNone(ExternalGeometry.project(self.matrix, (math.nan, 0, 0), (400, 300)))

        def test_menu_stays_inside_game_client(self):
            settings = default_external_settings()
            self.assertEqual(external_menu_rect(settings, (1920, 1080)), (40, 120, 610, 660))
            self.assertEqual(external_menu_rect(settings, (800, 600)), (40, 0, 610, 600))
            self.assertEqual(external_menu_rect(settings, (320, 240)), (0, 0, 320, 240))

        def test_menu_clamps_saved_screen_positions(self):
            settings = default_external_settings()
            settings['position'] = [-1920, 32768]
            self.assertEqual(external_menu_rect(settings, (1280, 720)), (0, 60, 610, 660))
            self.assertEqual(settings['position'], [-1920, 32768])

        def test_menu_drag_does_not_rewrite_dimensions(self):
            settings = default_external_settings()
            self.assertEqual(external_menu_rect(settings, (1280, 720), (200, 30)), (200, 30, 610, 660))
            self.assertEqual(external_menu_rect(settings, (480, 360), (200, 30)), (0, 0, 480, 360))
            self.assertEqual(settings['size'], [610, 660])
            self.assertEqual(settings['position'], [40, 120])

        def test_menu_window_state_can_omit_active(self):
            states = {'primary': {'hovered': False}, 'slider': {'active': False}}
            dpg = types.SimpleNamespace(get_item_state=lambda tag: states[tag])
            self.assertFalse(external_menu_interacting(dpg, {'value': 'slider'}))
            states['slider']['active'] = True
            self.assertTrue(external_menu_interacting(dpg, {'value': 'slider'}))
            states['slider']['active'] = False
            states['primary']['hovered'] = True
            self.assertFalse(external_menu_interacting(dpg, {'value': 'slider'}))
            states['primary']['active'] = True
            self.assertTrue(external_menu_interacting(dpg, {'value': 'slider'}))

        def test_menu_keeps_gui_title_bar(self):
            dpg = Mock()
            external_menu_panel(dpg, (610, 660))
            dpg.set_primary_window.assert_called_once_with('primary', False)
            panel = dpg.configure_item.call_args.kwargs
            self.assertEqual(panel['label'], 'External')
            self.assertFalse(panel['no_title_bar'])
            self.assertEqual((panel['width'], panel['height']), (610, 660))
            self.assertEqual(panel['pos'], (0, 0))

        def test_menu_avoids_repeated_renderer_updates(self):
            menu = object.__new__(ExternalMenuWindow)
            menu.native = types.SimpleNamespace(user=Mock(), gdi=Mock())
            menu.renderer = menu.handle = 10
            menu.opacity = menu.applied_opacity = 1.0
            menu.region = None
            menu.drag_armed = False
            menu.visible = False
            menu.rectangle = menu.panel = menu.drag = None
            rectangle = (80, 100, 800, 600)
            with patch.object(syntax, 'show_window') as show:
                self.assertTrue(menu.show(True, rectangle=rectangle))
                show.assert_not_called()
                self.assertEqual(menu.native.user.SetWindowPos.call_count, 1)
                menu.native.user.reset_mock()
                show.reset_mock()
                self.assertTrue(menu.show(True, rectangle=rectangle))
                show.assert_not_called()
                menu.native.user.SetWindowPos.assert_not_called()
                menu.native.user.reset_mock()
                resized = (120, 140, 900, 650)
                self.assertTrue(menu.show(True, rectangle=resized))
                self.assertEqual(menu.native.user.SetWindowPos.call_count, 1)
                self.assertEqual(menu.rectangle, resized)
                with patch.object(syntax, 'external_process_focused', return_value=False):
                    self.assertTrue(menu.show(True, os.getpid(), resized))
                self.assertFalse(menu.show(False))
                show.assert_called_once_with(10, False)

        def test_menu_wait_keeps_frame_deadline(self):
            menu = object.__new__(ExternalMenuWindow)
            menu.native = types.SimpleNamespace(user=Mock())
            menu.native.user.MsgWaitForMultipleObjectsEx.return_value = 0
            menu.input_at = 0
            menu.pump = Mock(return_value=True)
            with patch.object(time, 'monotonic', side_effect=(0, 0, 0.003, 0.02)):
                self.assertTrue(menu.wait(0.017))
            self.assertEqual(menu.pump.call_count, 2)
            waits = [call.args[2] for call in menu.native.user.MsgWaitForMultipleObjectsEx.call_args_list]
            self.assertEqual(waits[0], 17)
            self.assertIn(waits[1], (14, 15))

        def test_menu_restores_only_lost_startup_focus(self):
            menu = object.__new__(ExternalMenuWindow)
            menu.native = types.SimpleNamespace(user=Mock())
            user = menu.native.user
            user.GetForegroundWindow.return_value = 0
            user.IsWindow.return_value = True
            self.assertTrue(menu.restore_focus(42))
            user.SetForegroundWindow.assert_called_once_with(42)
            user.SetForegroundWindow.reset_mock()
            user.GetForegroundWindow.return_value = 99
            self.assertFalse(menu.restore_focus(42))
            user.GetForegroundWindow.return_value = 0
            user.IsWindow.return_value = False
            self.assertFalse(menu.restore_focus(42))
            self.assertFalse(menu.restore_focus(0))
            user.SetForegroundWindow.assert_not_called()

        def test_idle_menu_wait_wakes_for_input(self):
            menu = object.__new__(ExternalMenuWindow)
            menu.native = types.SimpleNamespace(user=Mock())
            menu.native.user.MsgWaitForMultipleObjectsEx.return_value = 0
            menu.input_at = 0
            def pump():
                menu.input_at = 0.001
                return True
            menu.pump = Mock(side_effect=pump)
            with patch.object(time, 'monotonic', return_value=0):
                self.assertTrue(menu.wait(0.05, wake_on_input=True))
            menu.pump.assert_called_once()

        def test_menu_wait_handles_close_and_failure(self):
            menu = object.__new__(ExternalMenuWindow)
            menu.native = types.SimpleNamespace(user=Mock())
            menu.input_at = 0
            menu.pump = Mock(return_value=False)
            with patch.object(time, 'monotonic', return_value=0):
                self.assertFalse(menu.wait(0.05))
                menu.native.user.MsgWaitForMultipleObjectsEx.return_value = 0xFFFFFFFF
                with self.assertRaises(OSError):
                    menu.wait(0.05)

        def test_menu_opacity_is_independent_of_background(self):
            self.assertEqual(default_external_settings()['opacity'], 1.0)
            for value in (0, 0.49, 0.5):
                self.assertEqual(ExternalSettings._validated({'schema': 3, 'opacity': value})['opacity'], 0.5)
            self.assertEqual(ExternalSettings._validated({'opacity': 0.96})['opacity'], 0.96)
            with tempfile.TemporaryDirectory() as directory:
                store = ExternalSettings(directory)
                self.assertEqual(store.update(acknowledged=True)['opacity'], 1.0)
                self.assertEqual(ExternalSettings(directory).read()['opacity'], 1.0)

        def test_old_transparency_moves_to_background(self):
            config = ExternalSettings._validated({'schema': 2, 'opacity': 0.5})
            self.assertEqual(config['opacity'], 1)
            self.assertEqual(config['background_opacity'], 0.5)

        def test_background_opacity_has_separate_range(self):
            settings = ExternalSettings._validated({'opacity': 0.8, 'background_opacity': 0})
            self.assertEqual(settings['opacity'], 0.8)
            self.assertEqual(settings['background_opacity'], 0)
            self.assertEqual(ExternalSettings._validated({'background_opacity': 5})['background_opacity'], 1)
            self.assertEqual(ExternalSettings._validated({'background_opacity': -5})['background_opacity'], 0)

        def test_black_background_tracks_menu_visibility(self):
            settings = default_external_settings()
            settings['background_opacity'] = 0.6
            waiting = {'state': 'waiting'}
            shown = render_external_surface(waiting, settings, (80, 60), (0, 0), True)
            hidden = render_external_surface(waiting, settings, (80, 60), (0, 0), False)
            self.assertEqual(shown.getpixel((79, 59)), (0, 0, 0, 153))
            self.assertEqual(hidden.getpixel((79, 59)), (0, 0, 0, 0))
            settings['opacity'] = 0.55
            self.assertEqual(render_external_surface(waiting, settings, (80, 60), (0, 0), True).getpixel((0, 0)), (0, 0, 0, 153))

        def test_background_transparency_endpoints(self):
            settings = default_external_settings()
            for opacity, alpha in ((0, 0), (1, 255)):
                settings['background_opacity'] = opacity
                image = render_external_surface({'state': 'waiting'}, settings, (80, 60), (0, 0), True)
                self.assertEqual(image.getpixel((40, 30)), (0, 0, 0, alpha))

        def test_framebuffer_preserves_transparent_pixels(self):
            pixels = array.array('f', [0, 0, 0, 0, 0.25, 0.125, 0, 0.5])
            image = external_framebuffer_image(pixels, (2, 1))
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 0, 0))
            red, green, blue, alpha = image.getpixel((1, 0))
            self.assertTrue(124 <= red <= 128)
            self.assertTrue(60 <= green <= 64)
            self.assertEqual(blue, 0)
            self.assertTrue(126 <= alpha <= 128)

        def test_framebuffer_skips_resized_frames(self):
            pixels = array.array('f', [0, 0, 0, 0])
            self.assertIsNone(external_framebuffer_image(pixels, (2, 1)))
            self.assertIsNone(external_framebuffer_image(pixels, (0, 1)))

        def test_framebuffer_keeps_premultiplied_channels(self):
            pixels = array.array('f', [0, 0, 0, 0, 0.25, 0.125, 0, 0.5])
            image = external_framebuffer_image(pixels, (2, 1), premultiplied=True)
            self.assertEqual(image.mode, 'RGBa')
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 0, 0))
            self.assertEqual(image.getpixel((1, 0)), (63, 31, 0, 127))
            self.assertEqual(image.tobytes('raw', 'BGRa'), bytes((0, 0, 0, 0, 0, 31, 63, 127)))

        def test_near_plane_is_clipped(self):
            matrix = (*self.matrix[:12], 0, 0, 1, 0)
            self.assertIsNone(ExternalGeometry.project(matrix, (0, 0, -1), (400, 300)))
            edge = ExternalGeometry.edge(matrix, (-0.5, 0, -1), (0.5, 0, 1), (400, 300))
            self.assertIsNotNone(edge)
            self.assertTrue(all(0 <= point[0] <= 400 and 0 <= point[1] <= 300 for point in edge))

        def test_screen_clipping_is_bounded(self):
            self.assertEqual(ExternalGeometry.clip_line((-10, 50), (110, 50), (100, 100)), ((0, 50), (100, 50)))
            self.assertIsNone(ExternalGeometry.clip_line((-10, -5), (110, -5), (100, 100)))
            self.assertIsNone(ExternalGeometry.clip_line((math.inf, 0), (10, 5), (100, 100)))

        def test_oriented_corners_and_box(self):
            corners = ExternalGeometry.corners(self.part)
            self.assertEqual(len(set(corners)), 8)
            self.assertEqual(ExternalGeometry.box(self.matrix, corners, (400, 300)), (0, 0, 400, 300))
            rotated = {**self.part, 'rotation': (0, 0, 1, 0, 1, 0, -1, 0, 0), 'size': (4, 2, 2)}
            self.assertEqual(max(point[2] for point in ExternalGeometry.corners(rotated)), 2)

        def test_ray_obb_handles_parallel_axes(self):
            self.assertAlmostEqual(ExternalGeometry.ray_box((0, 0, 4), (0, 0, -4), self.part), 0.375)
            self.assertIsNone(ExternalGeometry.ray_box((3, 0, 4), (3, 0, -4), self.part))
            self.assertFalse(ExternalGeometry.visible((0, 0, 4), (0, 0, -4), (self.part,)))

        def test_prediction_is_explicit_and_ballistic(self):
            settings = default_external_settings()['aim']
            self.assertEqual(ExternalGeometry.predict((0, 0, 100), (10, 5, 0), (0, 0, 0), settings), (0, 0, 100))
            settings.update(prediction=True, lead_x=0, lead_y=0, projectile_speed=100, drop=10)
            self.assertEqual(ExternalGeometry.predict((0, 0, 100), (10, 5, 0), (0, 0, 0), settings), (10, 10, 100))

        def test_camera_basis_is_orthonormal(self):
            for target in ((0, 0, -10), (0, 10, 0), (5, 3, -8)):
                rotation = ExternalGeometry.look_at((0, 0, 0), target)
                self.assertTrue(ExternalGeometry.rotation_valid(rotation))
                smooth = ExternalGeometry.smooth_rotation(self.part['rotation'], rotation, 0.2)
                self.assertTrue(ExternalGeometry.rotation_valid(smooth))
            self.assertIsNone(ExternalGeometry.look_at((0, 0, 0), (0, 0, 0)))

        def test_activation_drops_on_focus_loss(self):
            activation = ExternalActivation()
            settings = {'enabled': True, 'key_mode': 'toggle'}
            self.assertTrue(activation.active('aim', settings, True, True))
            self.assertTrue(activation.active('aim', settings, True, True))
            self.assertFalse(activation.active('aim', settings, False, False))
            self.assertFalse(activation.active('aim', settings, False, True))

    class ExternalMemoryTests(unittest.TestCase):

        def setUp(self):
            self.process = ExternalFixture()
            self.memory = ExternalMemory(self.process, self.process.profile, self.process.write_external)

        def tearDown(self):
            self.memory.close()

        def test_datamodel_services_and_strings(self):
            roots = self.memory.roots()
            self.assertEqual(roots['datamodel'], self.process.datamodel)
            self.assertEqual(roots['workspace'], self.process.workspace)
            self.assertEqual(roots['local_player'], self.process.local)
            self.assertEqual(roots['place_id'], 1234)
            self.assertEqual(self.memory.name(self.process.enemy_character), 'EnemyUser')
            self.assertEqual(self.memory.class_name(self.process.enemy_humanoid), 'Humanoid')

        def primary_candidate(self, loaded=0):
            datamodel = self.process.instance('DataModel', 'Previous')
            workspace = self.process.instance('Workspace', 'Workspace')
            players = self.process.instance('Players', 'Players')
            self.process.children(datamodel, [workspace, players])
            self.process.set(datamodel + self.process.offset('DataModel', 'Workspace'), workspace)
            self.process.set(datamodel + self.process.offset('DataModel', 'GameLoaded'), loaded, 'B')
            self.process.set(workspace + self.process.offset('Workspace', 'CurrentCamera'), self.process.camera)
            self.process.set(self.process.fake + self.process.offset('FakeDataModel', 'RealDataModel'), datamodel)
            fake = self.process.allocate(768)
            self.process.set(fake + self.process.offset('FakeDataModel', 'RealDataModel'), self.process.datamodel)
            self.process.set(self.process.visual + self.process.offset('VisualEngine', 'FakeDataModel'), fake)
            return datamodel

        def scheduler_candidate(self, count=600):
            self.memory.offsets['TaskScheduler'] = {'Pointer': 4384, 'JobStart': 0x10, 'JobEnd': 0x18, 'JobName': 0x40}
            self.memory.offsets['RenderJob'] = {'RealDataModel': 0x80, 'FakeDataModel': 0x88}
            scheduler = self.process.allocate(128)
            job = self.process.allocate(256)
            start = self.process.allocate(count * 16)
            self.process.set(self.process.base_address + 4384, scheduler)
            self.process.set(scheduler + 0x10, start)
            self.process.set(scheduler + 0x18, start + count * 16)
            self.process.string('RenderJob', job + 0x40)
            self.process.set(job + 0x80, self.process.datamodel)
            self.process.set(start + (count - 1) * 16, job)
            self.process.set(self.process.fake + self.process.offset('FakeDataModel', 'RealDataModel'), 0)
            return scheduler, start

        def test_stale_primary_uses_visual_candidate(self):
            stale = self.primary_candidate()
            self.process.set(stale + self.process.offset('DataModel', 'Workspace'), 0)
            self.process.children(stale, [])
            self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)
            self.assertEqual(self.process.writes, [])

        def test_unloaded_primary_uses_ready_alternate(self):
            self.primary_candidate()
            roots = self.memory.roots()
            self.assertEqual(roots['datamodel'], self.process.datamodel)
            self.assertTrue(roots['loaded'])

        def test_unreadable_primary_uses_ready_alternate(self):
            stale = self.primary_candidate(1)
            loaded = stale + self.process.offset('DataModel', 'GameLoaded')
            read = self.process.read
            with patch.object(self.process, 'read', side_effect=lambda address, size: None if address == loaded else read(address, size)):
                self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)

        def test_scheduler_candidates_are_paged(self):
            scheduler, start = self.scheduler_candidate()
            with patch.object(self.memory, 'read', wraps=self.memory.read) as read:
                self.assertEqual(self.memory.roots()['datamodel'], self.process.datamodel)
            pages = [call.args for call in read.call_args_list if start <= call.args[0] < start + 600 * 16]
            self.assertEqual(pages, [(start, 4096), (start + 4096, 4096), (start + 8192, 1408)])
            self.assertEqual(self.process.writes, [])

        def test_scheduler_stops_on_unreadable_page(self):
            scheduler, start = self.scheduler_candidate()
            original = self.memory.read
            with patch.object(self.memory, 'read', side_effect=lambda address, size: None if address == start else original(address, size)) as read:
                with self.assertRaisesRegex(ValueError, 'Scheduler page unreadable'):
                    self.memory.roots()
            pages = [call.args for call in read.call_args_list if start <= call.args[0] < start + 600 * 16]
            self.assertEqual(pages, [(start, 4096)])

        def test_scheduler_rejects_invalid_spans(self):
            scheduler, start = self.scheduler_candidate()
            for end in (start - 16, start + 1, 1 << 47):
                self.process.set(scheduler + 0x18, end)
                with self.assertRaisesRegex(ValueError, 'Invalid TaskScheduler pointer|Invalid scheduler layout'):
                    self.memory.roots()

        def test_scheduler_scan_has_an_overall_limit(self):
            scheduler, start = self.scheduler_candidate()
            self.process.set(scheduler + 0x18, start + (1 << 30))
            original = self.memory.read
            with patch.object(self.memory, 'read', side_effect=lambda address, size: bytes(size)
                if start <= address < start + (1 << 30) else original(address, size)) as read:
                with self.assertRaisesRegex(ValueError, 'Scheduler scan limit reached'):
                    self.memory.roots()
            pages = [call.args for call in read.call_args_list if start <= call.args[0] < start + (1 << 30)]
            self.assertEqual(len(pages), 64)
            self.assertEqual(sum(size for address, size in pages), 16384 * 16)

        def test_unreadable_loaded_flag_uses_verified_camera(self):
            loaded = self.process.datamodel + self.process.offset('DataModel', 'GameLoaded')
            read = self.process.read
            with patch.object(self.process, 'read', side_effect=lambda address, size: None if address == loaded else read(address, size)):
                roots = self.memory.roots()
            self.assertEqual(roots['datamodel'], self.process.datamodel)
            self.assertTrue(roots['loaded'])

        def test_invalid_loaded_flag_uses_verified_camera(self):
            for value in (2, 255):
                self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), value, 'B')
                roots = self.memory.roots()
                self.assertEqual(roots['datamodel'], self.process.datamodel)
                self.assertTrue(roots['loaded'])

        def test_unloaded_root_remains_unloaded(self):
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 0, 'B')
            self.assertFalse(self.memory.roots()['loaded'])

        def test_version_mismatch_never_writes(self):
            profile = copy.deepcopy(self.process.profile)
            profile['version'] = 'version-0123456789abcdef'
            with self.assertRaises(ValueError):
                ExternalMemory(self.process, profile, self.process.write_external)
            self.assertEqual(self.process.writes, [])

        def test_legacy_name_layout_is_supported(self):
            profile = copy.deepcopy(self.process.profile)
            profile['offsets']['Instance'].pop('NameContainer')
            profile['offsets']['Instance']['Name'] = 0x68
            memory = ExternalMemory(self.process, profile)
            self.assertEqual(memory.name(self.process.local), 'LocalUser')

        def test_children_reject_corrupt_vectors(self):
            children = self.memory.children(self.process.players)
            self.assertEqual(children, (self.process.local, self.process.enemy, self.process.friend))
            container = self.memory.field(self.process.players, 'Instance', 'ChildrenStart')
            self.process.set(container + self.process.offset('Instance', 'ChildrenEnd'), self.memory.scalar(container) + 3)
            with self.assertRaisesRegex(ValueError, 'Invalid children layout'):
                self.memory.children(self.process.players)

        def test_children_support_large_paged_vectors(self):
            self.process.children(self.process.players, [self.process.local] * 2500)
            self.assertEqual(self.memory.child_count(self.process.players), 2500)
            self.assertEqual(self.memory.children(self.process.players, 1, 2499), (self.process.local,))
            total, cursor, children = self.memory.child_page(self.process.players, 2499, 256)
            self.assertEqual((total, cursor), (2500, 2500))
            self.assertEqual(children, ((2499, self.process.local),))

        def test_children_page_reads_are_bounded(self):
            self.process.children(self.process.players, [self.process.local] * 5000)
            with patch.object(self.memory, 'read', wraps=self.memory.read) as read:
                total, cursor, children = self.memory.child_page(self.process.players, 0, 99999)
            self.assertEqual((total, cursor), (5000, 2048))
            self.assertLessEqual(max(call.args[1] for call in read.call_args_list), 32768)

        def test_children_accept_vectors_above_previous_limit(self):
            self.process.children(self.process.players, [self.process.local] * 70000)
            self.assertEqual(self.memory.child_count(self.process.players), 70000)
            self.assertEqual(self.memory.children(self.process.players, 1, 69999), (self.process.local,))
            self.assertEqual(tuple(self.memory.all_children(self.process.players)), (self.process.local,))

        def test_children_reject_invalid_address_spans(self):
            container = self.memory.field(self.process.players, 'Instance', 'ChildrenStart')
            start = self.memory.scalar(container)
            for end in (start - 16, 1 << 47):
                self.process.set(container + self.process.offset('Instance', 'ChildrenEnd'), end)
                with self.assertRaisesRegex(ValueError, 'Invalid children layout'):
                    self.memory.child_count(self.process.players)
                with self.assertRaisesRegex(ValueError, 'Invalid children layout'):
                    self.memory.children(self.process.players)

        def test_child_enumeration_stops_on_unreadable_page(self):
            with patch.object(self.memory, 'read', return_value=None) as read:
                with self.assertRaisesRegex(ValueError, 'Instance pointer unreadable'):
                    tuple(self.memory.all_children(self.process.players))
                self.assertLessEqual(read.call_count, 3)

        def test_services_are_reachable_after_first_page(self):
            folders = [self.process.instance('Folder', 'Folder' + str(index)) for index in range(550)]
            self.process.children(self.process.datamodel, [*folders, self.process.workspace, self.process.players, self.process.lighting])
            self.assertEqual(self.memory.roots()['players'], self.process.players)

        def test_name_container_uses_downloaded_suboffset(self):
            profile = copy.deepcopy(self.process.profile)
            profile['offsets']['Instance']['Name'] = 8
            container = self.process.allocate(64)
            self.process.string('NestedUser', container + 8)
            self.process.set(self.process.local + self.process.offset('Instance', 'NameContainer'), container)
            memory = ExternalMemory(self.process, profile)
            self.assertEqual(memory.name(self.process.local), 'NestedUser')

        def test_children_reject_invalid_page_arguments(self):
            for start, limit in ((-1, 10), (True, 10), (0, 0), (0, None), (5000, 10)):
                self.assertEqual(self.memory.child_page(self.process.players, start, limit)[2], ())

        def test_reads_are_bounded(self):
            self.assertIsNone(self.memory.read(1, 8))
            self.assertIsNone(self.memory.read(self.process.enemy, 65537))
            pointer = self.memory.field(self.process.enemy, 'Instance', 'NameContainer')
            self.process.set(pointer + 16, 100000)
            self.assertEqual(self.memory.text(pointer), '')

        def test_readonly_is_default(self):
            self.assertFalse(self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', 32))
            self.assertIsNone(self.memory.write_handle)
            self.assertEqual(self.process.writes, [])

        def test_only_typed_heap_fields_are_writable(self):
            self.memory.enable_writes(True)
            self.assertFalse(self.memory.journal.apply(self.process.datamodel, 'Humanoid.Walkspeed', 32))
            self.assertFalse(self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', math.nan))
            self.assertFalse(self.memory.journal.apply(self.process.local_humanoid, 'Unknown.Value', 32))
            self.assertFalse(self.memory.write_bytes(self.process.base_address + 8192, struct.pack('<f', 32)))
            self.assertEqual(self.process.writes, [])

        def test_executable_and_guard_pages_are_rejected(self):
            self.memory.enable_writes(True)
            for protect in (0x40, 0x20, 0x104, 1):
                self.process.protect = protect
                self.assertFalse(self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', 32))
            self.assertEqual(self.process.writes, [])

        def test_original_values_restore(self):
            address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.memory.enable_writes(True)
            self.assertTrue(self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', 32))
            self.assertEqual(self.memory.scalar(address, 'f'), 32)
            self.memory.enable_writes(False)
            self.assertEqual(self.memory.scalar(address, 'f'), 16)
            self.assertFalse(self.memory.write_enabled)

        def test_foreign_changes_are_not_overwritten(self):
            address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.memory.enable_writes(True)
            self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', 32)
            self.process.set(address, 24, 'f')
            self.assertFalse(self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', 48))
            self.memory.journal.restore()
            self.assertEqual(self.memory.scalar(address, 'f'), 24)

        def test_recycled_primitive_does_not_restore(self):
            part = self.process.enemy_parts['HumanoidRootPart']
            primitive = self.memory.field(part, 'BasePart', 'Primitive')
            self.memory.enable_writes(True)
            self.memory.journal.apply(part, 'Primitive.Size', (6, 6, 6))
            replacement = self.process.part('Replacement', (0, 0, 0))
            self.process.set(part + self.process.offset('BasePart', 'Primitive'), self.memory.field(replacement, 'BasePart', 'Primitive'))
            self.memory.journal.restore()
            self.assertEqual(struct.unpack('<3f', self.memory.read(primitive + self.process.offset('Primitive', 'Size'), 12)), (6, 6, 6))

        def test_collision_mask_preserves_other_flags(self):
            part = self.process.local_parts['HumanoidRootPart']
            primitive = self.memory.field(part, 'BasePart', 'Primitive')
            address = primitive + self.process.offset('Primitive', 'Flags')
            self.memory.enable_writes(True)
            self.assertTrue(self.memory.journal.apply(part, 'Primitive.Flags', 32))
            self.assertFalse(self.memory.journal.apply(part, 'Primitive.Flags', 0))
            self.memory.journal.restore()
            self.assertEqual(self.memory.scalar(address, 'B'), 40)

        def test_clock_and_fov_use_native_units(self):
            self.memory.enable_writes(True)
            self.assertTrue(self.memory.journal.apply(self.process.lighting, 'Lighting.ClockTime', 21600000000))
            self.assertTrue(self.memory.journal.apply(self.process.camera, 'Camera.FieldOfView', math.radians(90)))
            fields = {item['field']: item['value'] for item in self.memory.properties(self.process.lighting)}
            self.assertEqual(fields['Lighting.ClockTime'], 6)
            fields = {item['field']: item['value'] for item in self.memory.properties(self.process.camera)}
            self.assertAlmostEqual(fields['Camera.FieldOfView'], 90, places=4)

        def test_spectate_requires_humanoid_subject(self):
            self.memory.enable_writes(True)
            self.assertFalse(self.memory.journal.apply(self.process.camera, 'Camera.CameraSubject', self.process.workspace))
            self.assertTrue(self.memory.journal.apply(self.process.camera, 'Camera.CameraSubject', self.process.enemy_humanoid))

        def test_failed_write_has_no_restore_lease(self):
            self.memory.enable_writes(True)
            self.process.denied = True
            self.assertFalse(self.memory.journal.apply(self.process.local_humanoid, 'Humanoid.Walkspeed', 32))
            self.assertEqual(self.memory.journal.leases, {})

    class ExplorerFixture:

        def __init__(self):
            self.nodes = {}

            def add(address, name, kind, parent):
                self.nodes[address] = {'address': address, 'name': name, 'class': kind, 'parent': parent, 'children': (),
                    'properties': [{'field': field, 'value': value, 'readonly': True} for field, value in (('Name', name), ('ClassName', kind))]}
                if parent in self.nodes:
                    self.nodes[parent]['children'] += (address,)
                return address
            for address, name, kind, parent in ((0x10000, 'game', 'DataModel', 0),
                (0x11000, 'Workspace', 'Workspace', 0x10000), (0x12000, 'Players', 'Players', 0x10000),
                (0x13000, 'Lighting', 'Lighting', 0x10000), (0x14000, 'Camera', 'Camera', 0x11000),
                (0x15000, 'Character', 'Model', 0x11000), (0x15100, 'Humanoid', 'Humanoid', 0x15000),
                (0x15200, 'HumanoidRootPart', 'Part', 0x15000), (0x12100, 'Player', 'Player', 0x12000)):
                add(address, name, kind, parent)
            address = 0x16000

            def create(name, kind, parent):
                nonlocal address
                address += 0x100
                return add(address, name, kind, parent)
            services = {kind: create(kind, kind, 0x10000) for kind in ('StarterPlayer', 'StarterGui', 'StarterPack',
                'ReplicatedStorage', 'ReplicatedFirst', 'ServerScriptService', 'SoundService', 'TextChatService')}
            scripts = create('StarterPlayerScripts', 'StarterPlayerScripts', services['StarterPlayer'])
            create('CameraScript', 'LocalScript', scripts)
            scripts = create('PlayerScripts', 'PlayerScripts', 0x12100)
            module = create('PlayerModule', 'ModuleScript', scripts)
            create('CameraModule', 'ModuleScript', module)
            self.tree = ExternalExplorerTree(self, 0x10000)
            self.tree.expand()
            self.tree.inspect(0x13000)

        def instance(self, address):
            node = self.nodes.get(address) if type(address) is int else None
            return {key: node[key] for key in ('address', 'name', 'class', 'parent')} if node else None

        def child_count(self, address):
            return len(self.nodes.get(address, {}).get('children', ()))

        def child_page(self, address, start_index=0, limit=512):
            children = self.nodes.get(address, {}).get('children', ())
            end = min(len(children), start_index + limit)
            return len(children), end, tuple((index, children[index]) for index in range(start_index, end))

        def properties(self, address):
            return copy.deepcopy(self.nodes.get(address, {}).get('properties', ()))

    class ExternalExplorerTests(unittest.TestCase):

        def setUp(self):
            self.memory = ExplorerFixture()
            self.tree = self.memory.tree

        def find(self, name, parent=None):
            return next(address for address, node in self.memory.nodes.items()
                if node['name'] == name and (parent is None or node['parent'] == parent))

        def grow(self, parent, count):
            children = tuple(0x50000 + index * 8 for index in range(count))
            self.memory.nodes[parent]['children'] = children
            for index, address in enumerate(children):
                self.memory.nodes[address] = {'address': address, 'name': 'Node' + str(index), 'class': 'Folder',
                    'parent': parent, 'children': (), 'properties': ()}

        def test_all_root_services_are_visible(self):
            items = self.tree.snapshot()['items']
            names = {item.get('name') for item in items}
            self.assertTrue({'StarterPlayer', 'StarterGui', 'StarterPack', 'ReplicatedStorage',
                'ReplicatedFirst', 'ServerScriptService', 'SoundService', 'TextChatService'} <= names)
            self.assertEqual(items[0]['class'], 'DataModel')

        def test_unavailable_root_keeps_retry_address(self):
            with patch.object(self.memory, 'instance', return_value=None):
                tree = ExternalExplorerTree(self.memory, 0x10000)
            self.assertEqual(tree.snapshot()['address'], 0)
            self.assertEqual(tree.snapshot()['items'], ())
            self.assertFalse(tree.expand())

        def test_scripts_load_lazily(self):
            starter = self.find('StarterPlayer')
            scripts = self.find('StarterPlayerScripts', starter)
            script = self.find('CameraScript', scripts)
            self.assertNotIn(scripts, self.tree.allowed)
            self.assertFalse(self.tree.expand(script))
            self.tree.expand(starter)
            self.assertIn(scripts, self.tree.allowed)
            self.assertNotIn(script, self.tree.allowed)
            self.tree.expand(scripts)
            self.assertTrue(self.tree.inspect(script))
            self.assertTrue(self.tree.snapshot()['path'].endswith('StarterPlayerScripts / CameraScript'))

        def test_player_scripts_are_reachable(self):
            self.tree.expand(0x12000)
            self.tree.expand(0x12100)
            scripts = self.find('PlayerScripts', 0x12100)
            self.tree.expand(scripts)
            module = self.find('PlayerModule', scripts)
            self.tree.expand(module)
            child = self.find('CameraModule', module)
            self.assertTrue(self.tree.inspect(child))
            self.assertEqual(self.tree.properties[1]['value'], 'ModuleScript')

        def test_expansion_is_inline(self):
            self.tree.expand(0x11000)
            items = self.tree.snapshot()['items']
            index = next(index for index, item in enumerate(items) if item['address'] == 0x11000)
            self.assertEqual(items[index + 1]['address'], 0x14000)
            self.assertEqual(items[index + 1]['depth'], items[index]['depth'] + 1)
            self.assertGreater(next(index for index, item in enumerate(items) if item['address'] == 0x12000), index + 1)

        def test_other_expansions_preserve_selection(self):
            self.tree.inspect(0x13000)
            before = copy.deepcopy(self.tree.properties)
            self.tree.expand(0x12000)
            self.assertEqual(self.tree.selected, 0x13000)
            self.assertEqual(self.tree.properties, before)

        def test_collapse_reclaims_only_descendants(self):
            self.tree.expand(0x11000)
            self.tree.expand(0x15000)
            self.tree.inspect(0x15200)
            self.tree.expand(0x12000)
            self.tree.expand(0x11000, expanded=False)
            self.assertNotIn(0x15200, self.tree.allowed)
            self.assertIn(0x12100, self.tree.allowed)
            self.assertEqual(self.tree.selected, 0)
            self.assertEqual(self.tree.properties, ())
            self.assertIn(0x11000, self.tree.allowed)

        def test_refresh_preserves_valid_expansion(self):
            self.tree.expand(0x11000)
            self.tree.expand(0x15000)
            self.tree.inspect(0x15200)
            self.tree.refresh()
            self.assertTrue(self.tree.nodes[0x11000]['expanded'])
            self.assertTrue(self.tree.nodes[0x15000]['expanded'])
            self.assertEqual(self.tree.selected, 0x15200)

        def test_refresh_prunes_removed_objects(self):
            self.tree.inspect(0x13000)
            self.memory.nodes[0x10000]['children'] = tuple(address for address in self.memory.nodes[0x10000]['children'] if address != 0x13000)
            self.tree.refresh()
            self.assertNotIn(0x13000, self.tree.allowed)
            self.assertEqual(self.tree.selected, 0)

        def test_reparented_objects_are_not_known(self):
            self.tree.inspect(0x13000)
            self.memory.nodes[0x13000]['parent'] = 0x11000
            self.assertFalse(self.tree.known(0x13000))
            self.assertFalse(self.tree.inspect(0x13000))
            self.assertEqual(self.tree.selected, 0)

        def test_unknown_addresses_are_rejected(self):
            before = self.tree.snapshot()
            for address in (123456, [], '65536', True):
                self.assertFalse(self.tree.inspect(address))
                self.assertFalse(self.tree.known(address))
            self.assertEqual(self.tree.snapshot(), before)

        def test_pages_extend_the_existing_branch(self):
            self.grow(0x11000, 600)
            self.tree.expand(0x11000)
            self.assertEqual(len(self.tree.nodes[0x11000]['children']), EXPLORER_PAGE)
            self.assertTrue(any(item.get('load_more') for item in self.tree.snapshot()['items']))
            self.tree.expand(0x11000, more=True)
            self.assertEqual(len(self.tree.nodes[0x11000]['children']), EXPLORER_PAGE * 2)
            self.tree.expand(0x11000, more=True)
            self.assertEqual(len(self.tree.nodes[0x11000]['children']), 600)
            self.assertEqual(self.tree.nodes[0x11000]['cursor'], 600)

        def test_pages_skip_invalid_entries(self):
            self.grow(0x11000, 600)
            first = self.memory.nodes[0x11000]['children'][0]
            self.memory.nodes.pop(first)
            for index in range(3):
                self.tree.expand(0x11000, more=index > 0)
            self.assertEqual(len(self.tree.nodes[0x11000]['children']), 599)
            self.assertEqual(self.tree.nodes[0x11000]['cursor'], 600)

        def test_refresh_keeps_loaded_pages(self):
            self.grow(0x11000, 600)
            for index in range(3):
                self.tree.expand(0x11000, more=index > 0)
            self.tree.refresh()
            self.assertEqual(len(self.tree.nodes[0x11000]['children']), 600)

        def test_all_nodes_above_previous_limit_are_reachable(self):
            self.grow(0x11000, 5000)
            for index in range(20):
                self.tree.expand(0x11000, more=index > 0)
            self.assertGreater(len(self.tree.allowed), 5000)
            snapshot = self.tree.snapshot()
            self.assertEqual(len(self.tree.nodes[0x11000]['children']), 5000)
            self.assertFalse(any(item.get('load_more') for item in snapshot['items']))
            self.assertNotIn('limit', snapshot)
            last = self.memory.nodes[0x11000]['children'][-1]
            self.assertTrue(self.tree.inspect(last))
            self.tree.refresh()
            self.assertEqual(self.tree.selected, last)
            self.tree.expand(0x11000, expanded=False)
            self.assertLess(len(self.tree.allowed), EXPLORER_PAGE)
            self.assertTrue(self.tree.expand(0x12000))
            self.assertIn(0x12100, self.tree.allowed)

        def test_deep_objects_have_no_total_depth_limit(self):
            parent = 0x11000
            chain = [0x90000 + index * 8 for index in range(300)]
            for index, address in enumerate(chain):
                self.memory.nodes[parent]['children'] = (address,)
                self.memory.nodes[address] = {'address': address, 'name': 'Level' + str(index), 'class': 'Folder',
                    'parent': parent, 'children': (), 'properties': ()}
                self.assertTrue(self.tree.expand(parent))
                parent = address
            self.assertTrue(self.tree.inspect(chain[-1]))
            snapshot = self.tree.snapshot()
            self.assertGreater(max(item['depth'] for item in snapshot['items']), 128)
            self.assertTrue(snapshot['path'].endswith('Level299'))
            self.tree.refresh()
            self.assertTrue(self.tree.known(chain[-1]))
            self.tree.expand(0x11000, expanded=False)
            self.assertFalse(self.tree.known(chain[-1]))

        def test_parent_cycles_fail_without_depth_cap(self):
            self.tree.expand(0x11000)
            self.memory.nodes[0x11000]['parent'] = 0x15000
            self.tree.nodes[0x11000]['parent'] = 0x15000
            self.assertFalse(self.tree.known(0x15000))
            self.tree.snapshot()
            self.tree._discard(0x11000)
            self.assertNotIn(0x15000, self.tree.allowed)

        def test_published_snapshot_is_immutable(self):
            before = self.tree.snapshot()
            self.tree.expand(0x11000)
            row = next(item for item in before['items'] if item['address'] == 0x11000)
            self.assertFalse(row['expanded'])

    class ExternalEngineTests(unittest.TestCase):

        def setUp(self):
            self.directory = tempfile.TemporaryDirectory()
            self.engine, self.process, self.controller = external_fixture_engine(self.directory.name)

        def tearDown(self):
            self.engine.shutdown()
            self.directory.cleanup()

        def test_real_snapshot_contains_r6_and_r15(self):
            self.engine.tick(1)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'ready')
            self.assertEqual(len(snapshot['entities']), 2)
            self.assertEqual(snapshot['local']['id'], self.process.local)
            self.assertIn('Left Arm', snapshot['local']['parts'])
            self.assertIn('LeftHand', snapshot['entities'][0]['parts'])
            self.assertEqual(self.process.writes, [])

        def test_cached_metadata_reduces_reads(self):
            self.engine.tick(1)
            first = self.process.read_count
            self.engine.tick(1.04)
            self.assertLess(self.process.read_count - first, first // 2)

        def test_rendering_performs_no_process_reads(self):
            self.engine.tick(1)
            before = self.process.read_count
            image = render_external_overlay(self.engine.snapshot(), self.engine.config, (400, 300), (240, 120))
            self.assertEqual(image.mode, 'RGBA')
            self.assertIsNotNone(image.getbbox())
            self.assertEqual(self.process.read_count, before)

        def test_aim_filters_teammates_and_ignored(self):
            self.engine.tick(1)
            settings = copy.deepcopy(self.engine.config['aim'])
            target = ExternalTargeting.choose(self.engine.snapshot(), settings, (400, 300), (180, 120))
            self.assertEqual(target['id'], self.process.enemy)
            self.engine.config['ignored'] = [2]
            self.engine.tick(1.04)
            self.assertIsNone(ExternalTargeting.choose(self.engine.snapshot(), settings, (400, 300), (180, 120)))

        def test_occlusion_is_cached_not_injected(self):
            self.engine.config['aim']['wall_check'] = True
            self.engine.tick(1)
            snapshot = self.engine.snapshot()
            self.assertGreater(snapshot['obstacles'], 0)
            enemy = next(entity for entity in snapshot['entities'] if entity['id'] == self.process.enemy)
            self.assertFalse(enemy['visible'])
            self.assertIsNone(ExternalTargeting.choose(snapshot, self.engine.config['aim'], (400, 300), (240, 120)))
            self.assertEqual(self.process.writes, [])

        def test_mouse_aim_requires_key_and_focus(self):
            self.engine.config['aim']['enabled'] = True
            self.engine.tick(1)
            self.assertEqual(self.controller.moves, [])
            self.controller.keys.add(2)
            self.engine.tick(1.04)
            self.assertTrue(self.controller.moves)
            self.assertEqual(self.process.writes, [])
            count = len(self.controller.moves)
            self.engine.focus(focused=False)
            self.engine.tick(1.08)
            self.assertEqual(len(self.controller.moves), count)
            self.assertEqual(self.engine.snapshot()['state'], 'paused')

        def test_menu_interaction_blocks_combat(self):
            self.engine.config['aim']['enabled'] = True
            self.controller.keys.add(2)
            self.engine.focus(blocked=True)
            self.engine.tick(1)
            self.assertEqual(self.controller.moves, [])
            self.assertIsNone(self.engine.snapshot().get('target'))

        def test_camera_aim_respects_write_access(self):
            self.engine.config['aim'].update(enabled=True, mode='camera')
            self.controller.keys.add(2)
            self.engine.tick(1)
            self.assertEqual(self.process.writes, [])
            self.engine.config['world']['writes'] = True
            self.engine.tick(1.04)
            self.assertTrue(self.process.writes)
            self.assertEqual(self.controller.moves, [])

        def test_trigger_delay_and_rate_are_real(self):
            self.engine.config['trigger']['enabled'] = True
            self.controller.keys.add(5)
            self.engine.focus(cursor=(240, 120))
            self.engine.tick(1)
            self.engine.tick(1.1)
            self.assertEqual(self.controller.clicks, 0)
            self.engine.tick(1.2)
            self.assertEqual(self.controller.clicks, 1)
            self.engine.tick(1.25)
            self.assertEqual(self.controller.clicks, 1)
            self.engine.tick(1.4)
            self.assertEqual(self.controller.clicks, 2)

        def test_modifications_restore_on_focus_loss(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True, speed=32)
            self.engine.tick(1)
            address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.assertEqual(self.engine.memory.scalar(address, 'f'), 32)
            self.engine.focus(focused=False)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.memory.scalar(address, 'f'), 16)
            self.assertFalse(self.engine.memory.write_enabled)

        def test_background_tab_inspection_is_readonly(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True)
            self.engine.config['aim']['enabled'] = True
            self.controller.keys.add(2)
            self.engine.focus(focused=False, inspect=True)
            self.engine.tick(1)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertEqual(len(self.engine.snapshot()['entities']), 2)
            self.assertFalse(self.engine.snapshot()['writes'])
            self.assertEqual(self.process.writes, [])
            self.assertEqual(self.controller.moves, [])
            self.engine.command('explore', address=self.process.workspace)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['explorer']['address'], self.process.workspace)
            self.assertEqual(self.process.writes, [])

        def test_menu_edits_work_without_roblox_focus(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True, speed=44)
            self.engine.config['aim']['enabled'] = True
            self.controller.keys.add(2)
            self.engine.focus(focused=False, inspect=True, editing=True, blocked=True)
            self.engine.tick(1)
            address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.assertTrue(self.engine.snapshot()['writes'])
            self.assertEqual(self.engine.memory.scalar(address, 'f'), 44)
            self.assertEqual(self.controller.moves, [])

        def test_background_inspection_restores_previous_writes(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True, speed=32)
            self.engine.tick(1)
            address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.engine.focus(focused=False, inspect=True)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.memory.scalar(address, 'f'), 16)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertFalse(self.engine.snapshot()['writes'])

        def test_respawn_invalidates_part_cache(self):
            self.engine.tick(1)
            new_player, character, humanoid, parts = self.process.player('Respawned', 4, self.process.other_team, 2)
            self.process.set(self.process.enemy + self.process.offset('Player', 'ModelInstance'), character)
            self.engine.tick(1.04)
            enemy = next(entity for entity in self.engine.snapshot()['entities'] if entity['id'] == self.process.enemy)
            self.assertEqual(enemy['character'], character)
            self.assertEqual(enemy['humanoid'], humanoid)

        def test_explorer_traverses_only_known_nodes(self):
            self.engine.tick(1)
            explorer = self.engine.snapshot()['explorer']
            self.assertEqual(explorer['address'], self.process.datamodel)
            self.assertEqual(explorer['parent'], 0)
            self.engine.command('explore', address=self.process.workspace)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['explorer']['parent'], self.process.datamodel)
            self.engine.command('explore', address=123456)
            self.engine.tick(1.08)
            self.assertEqual(self.engine.snapshot()['explorer']['address'], self.process.workspace)

        def test_explorer_includes_unlisted_services(self):
            starter = self.process.instance('StarterPlayer', 'StarterPlayer')
            scripts = self.process.instance('StarterPlayerScripts', 'StarterPlayerScripts')
            script = self.process.instance('LocalScript', 'ControlScript')
            self.process.children(starter, [scripts])
            self.process.children(scripts, [script])
            self.process.children(self.process.datamodel, [self.process.workspace, self.process.players, self.process.lighting, starter])
            self.engine.tick(1)
            self.assertIn(starter, self.engine.explorer_allowed)
            self.assertNotIn(script, self.engine.explorer_allowed)
            self.engine.command('explore', address=starter)
            self.engine.tick(1.04)
            self.engine.command('explore', address=scripts)
            self.engine.tick(1.08)
            self.engine.command('inspect', address=script)
            self.engine.tick(1.12)
            self.assertEqual(self.engine.snapshot()['explorer']['selected'], script)
            self.assertEqual(self.process.writes, [])

        def test_explorer_retries_transient_root_reads(self):
            self.engine.tick(1)
            with patch.object(self.engine.memory, 'instance', return_value=None):
                self.engine.explorer_tree = ExternalExplorerTree(self.engine.memory, self.process.datamodel)
                self.engine.explorer_allowed = self.engine.explorer_tree.allowed
                self.engine.explorer = self.engine.explorer_tree.snapshot()
            self.assertEqual(self.engine.explorer['address'], 0)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['explorer']['address'], self.process.datamodel)
            self.assertIn(self.process.workspace, self.engine.explorer_allowed)

        def test_explorer_reparenting_blocks_property_writes(self):
            self.engine.config['world']['writes'] = True
            self.engine.tick(1)
            self.process.set(self.process.lighting + self.process.offset('Instance', 'Parent'), self.process.workspace)
            self.engine.command('property', address=self.process.lighting, field='Lighting.Brightness', value=6)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.memory.field(self.process.lighting, 'Lighting', 'Brightness', 'f'), 1)
            self.assertEqual(self.process.writes, [])

        def test_property_edits_use_guarded_writer(self):
            self.engine.config['world']['writes'] = True
            self.engine.tick(1)
            self.engine.command('property', address=self.process.lighting, field='Lighting.ClockTime', value=6)
            self.engine.tick(1.04)
            address = self.process.lighting + self.process.offset('Lighting', 'ClockTime')
            self.assertEqual(self.engine.memory.scalar(address, 'q'), 21600000000)
            self.engine.command('property', address=self.process.enemy_humanoid, field='Humanoid.Walkspeed', value=32)
            self.engine.tick(1.08)
            address = self.process.enemy_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.assertEqual(self.engine.memory.scalar(address, 'f'), 16)

        def test_status_reports_actual_player_count(self):
            self.engine.tick(1)
            status = config_json((Path(self.directory.name) / 'external' / 'status.json').read_bytes())
            self.assertEqual(status['players'], 2)
            self.assertEqual(status['state'], 'ready')
            self.assertFalse(status['writes'])

        def test_offsets_mismatch_closes_process(self):
            self.process.identity['version'] = 'version-0123456789abcdef'
            self.engine.tick(1)
            self.assertEqual(self.engine.snapshot()['state'], 'mismatch')
            self.assertFalse(self.process.running)
            self.assertEqual(self.process.writes, [])

        def test_loading_never_uses_stale_camera(self):
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 0, 'B')
            self.engine.tick(1)
            self.assertEqual(self.engine.snapshot()['state'], 'loading')
            self.assertEqual(self.engine.snapshot()['entities'], ())

        def test_unreadable_loaded_flag_uses_verified_camera(self):
            self.engine.tick(1)
            loaded = self.process.datamodel + self.process.offset('DataModel', 'GameLoaded')
            read = self.process.read
            with patch.object(self.process, 'read', side_effect=lambda address, size: None if address == loaded else read(address, size)):
                self.engine.tick(1.04)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'ready')
            self.assertEqual(len(snapshot['entities']), 2)
            self.assertNotEqual(self.engine.cache.root_at, -math.inf)
            self.assertEqual(self.process.writes, [])

        def test_invalid_loaded_flag_uses_verified_camera(self):
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 2, 'B')
            self.engine.tick(1)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'ready')
            self.assertEqual(len(snapshot['entities']), 2)
            self.assertEqual(self.process.writes, [])

        def test_missing_camera_keeps_loading_detail(self):
            self.process.set(self.process.workspace + self.process.offset('Workspace', 'CurrentCamera'), 0)
            self.engine.tick(1)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'loading')
            self.assertEqual(snapshot['message'], 'Camera not ready')
            self.assertEqual(external_status_message(snapshot), 'Camera not ready')
            self.assertEqual(snapshot['entities'], ())

        def test_camera_failure_refreshes_cached_roots(self):
            self.engine.tick(1)
            camera = self.process.instance('Camera', 'Replacement')
            for field, size in (('Position', 12), ('Rotation', 36)):
                offset = self.process.offset('Camera', field)
                self.process.write(camera + offset, self.process.read(self.process.camera + offset, size))
            self.process.set(self.process.workspace + self.process.offset('Workspace', 'CurrentCamera'), camera)
            self.process.write(self.process.camera + self.process.offset('Camera', 'Rotation'), bytes(36))
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['state'], 'error')
            self.assertEqual(self.engine.cache.root_at, -math.inf)
            self.engine.tick(1.08)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertEqual(self.engine.snapshot()['roots']['camera'], camera)

        def test_refresh_runs_before_loading_frame(self):
            self.engine.tick(1)
            self.engine.cache.root_at = 100
            self.engine.command('refresh')
            with patch.object(self.engine.profiles, 'document', wraps=self.engine.profiles.document) as document, \
                patch.object(self.engine.cache, 'frame', side_effect=ValueError('Roblox game loading')):
                self.engine.tick(1.04)
            document.assert_called_once_with(self.process.profile['version'], force=True)
            self.assertEqual(self.engine.cache.root_at, -math.inf)
            self.assertEqual(self.engine.cache.metadata, {})
            self.assertEqual(self.engine.memory.classes, {})
            self.assertEqual(self.engine.snapshot()['state'], 'loading')
            self.assertEqual(self.process.writes, [])

        def test_refresh_bypasses_attachment_cooldown(self):
            self.engine.retry_at = 100
            self.engine.command('refresh')
            with patch.object(self.engine.profiles, 'document', wraps=self.engine.profiles.document) as document:
                self.engine.tick(1)
            document.assert_called_once_with(self.process.profile['version'], force=True)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertEqual(self.process.writes, [])

        def test_loading_discards_deferred_property_writes(self):
            self.engine.config['world']['writes'] = True
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 0, 'B')
            self.engine.command('property', address=self.process.lighting, field='Lighting.Brightness', value=6)
            self.engine.tick(1)
            self.assertEqual(self.engine.snapshot()['state'], 'loading')
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 1, 'B')
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertEqual(self.engine.memory.field(self.process.lighting, 'Lighting', 'Brightness', 'f'), 1)
            self.assertEqual(self.process.writes, [])

        def test_network_version_words_do_not_imply_mismatch(self):
            with patch.object(self.engine.profiles, 'document', side_effect=requests.ConnectionError('version endpoint not ready')):
                self.engine.tick(1)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'error')
            self.assertEqual(snapshot['message'], 'version endpoint not ready')
            self.assertEqual(external_status_message(snapshot), 'version endpoint not ready')
            self.assertEqual(self.process.writes, [])

        def test_invalid_action_is_rejected(self):
            with self.assertRaises(ValueError):
                self.engine.command('execute')

        def test_place_change_invalidates_explorer_selection(self):
            self.engine.config['world']['writes'] = True
            self.engine.tick(1)
            self.engine.command('inspect', address=self.process.lighting)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['explorer']['selected'], self.process.lighting)
            self.engine.command('property', address=self.process.lighting, field='Lighting.Brightness', value=6)
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'PlaceId'), 5678)
            self.engine.tick(2)
            self.assertEqual(self.engine.snapshot()['roots']['place_id'], 5678)
            self.assertEqual(self.engine.snapshot()['explorer']['selected'], 0)
            self.assertEqual(self.engine.manual, set())
            self.assertEqual(self.engine.memory.field(self.process.lighting, 'Lighting', 'Brightness', 'f'), 1)

        def test_loading_is_detected_between_root_refreshes(self):
            self.engine.tick(1)
            self.process.set(self.process.datamodel + self.process.offset('DataModel', 'GameLoaded'), 0, 'B')
            self.engine.tick(1.04)
            self.assertEqual(self.engine.snapshot()['state'], 'loading')
            self.assertEqual(self.engine.snapshot()['entities'], ())

        def test_automatic_offset_refresh_restores_before_network(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True)
            self.engine.tick(1)
            address = self.process.local_humanoid + self.process.offset('Humanoid', 'Walkspeed')
            self.assertEqual(self.engine.memory.scalar(address, 'f'), 32)

            def document(version, force=False):
                self.assertFalse(self.engine.memory.write_enabled)
                self.assertEqual(struct.unpack('<f', self.process.read(address, 4))[0], 16)
                raise requests.ConnectionError('offline')
            with patch.object(self.engine.profiles, 'document', side_effect=document):
                self.engine.tick(31)
            self.assertEqual(self.engine.snapshot()['state'], 'error')

        def test_all_players_are_enumerated_without_limit(self):
            players = [self.process.local, self.process.enemy, self.process.friend]
            for index in range(270):
                player = self.process.instance('Player', 'Extra' + str(index))
                self.process.set(player + self.process.offset('Player', 'ModelInstance'), self.process.enemy_character)
                self.process.set(player + self.process.offset('Player', 'Team'), self.process.other_team)
                self.process.set(player + self.process.offset('Player', 'UserId'), 1000 + index)
                players.append(player)
            self.process.children(self.process.players, players)
            self.engine.tick(1)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'ready')
            self.assertEqual(len(snapshot['entities']), 272)
            self.assertIn(players[-1], {entity['id'] for entity in snapshot['entities']})
            self.assertNotIn('max_players', self.engine.config)

        def test_no_game_has_no_fabricated_players(self):
            self.engine.focus(focused=False, pid=0)
            with patch.object(self.engine, 'process_factory') as attach:
                self.engine.tick(1)
                attach.assert_not_called()
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'waiting')
            self.assertEqual(snapshot['entities'], ())
            self.assertIsNone(snapshot['local'])
            explorer = snapshot['explorer']
            self.assertEqual(explorer['count'], 0)
            self.assertEqual(len(explorer['items']), 1)
            self.assertEqual(explorer['items'][0]['name'], 'Workspace')
            self.assertTrue(explorer['items'][0]['placeholder'])
            self.assertEqual(explorer['properties'], ())

        def test_game_exit_clears_live_explorer(self):
            self.engine.tick(1)
            self.process.running = False
            self.engine.focus(focused=False, pid=0)
            self.engine.tick(2)
            snapshot = self.engine.snapshot()
            self.assertEqual(snapshot['state'], 'waiting')
            self.assertEqual(snapshot['entities'], ())
            self.assertEqual(snapshot['explorer'], empty_external_explorer())
            self.assertIsNone(self.engine.memory)
            self.assertEqual(self.engine.explorer_allowed, set())

        def test_manual_offset_commands_are_not_available(self):
            for action in ('refresh_offsets', 'import_profile'):
                with self.assertRaises(ValueError):
                    self.engine.command(action)

        def test_automatic_profile_change_rebinds_after_restore(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True)
            self.engine.tick(1)
            old = self.process
            address = old.local_humanoid + old.offset('Humanoid', 'Walkspeed')
            replacement = ExternalFixture()
            profile = copy.deepcopy(replacement.profile)
            profile['offsets']['Humanoid']['RigType'] += 8
            self.engine.profiles.profile = profile
            with patch.object(self.engine, 'process_factory', return_value=replacement):
                self.engine.tick(31)
            self.assertEqual(self.engine.snapshot()['state'], 'ready')
            self.assertFalse(old.running)
            self.assertEqual(struct.unpack('<f', old.read(address, 4))[0], 16)
            self.assertIs(self.engine.memory.process, replacement)
            self.assertEqual(self.engine.memory.profile, validate_external_profile(profile))

        def test_toggle_does_not_activate_from_held_key_on_refocus(self):
            self.engine.config['aim'].update(enabled=True, key_mode='toggle')
            self.controller.keys.add(2)
            self.engine.tick(1)
            self.assertTrue(self.controller.moves)
            self.engine.focus(focused=False)
            self.engine.tick(1.04)
            count = len(self.controller.moves)
            self.engine.focus(focused=True)
            self.engine.tick(1.08)
            self.assertEqual(len(self.controller.moves), count)

        def test_boolean_properties_accept_mouse_drag_values(self):
            self.engine.config['world']['writes'] = True
            self.engine.tick(1)
            self.engine.command('property', address=self.process.lighting, field='Lighting.GlobalShadows', value=0.0)
            self.engine.tick(1.04)
            self.assertEqual(self.engine.memory.field(self.process.lighting, 'Lighting', 'GlobalShadows', 'B'), 0)

        def test_thread_shutdown_restores_modifications(self):
            self.engine.config['world'].update(writes=True, speed_enabled=True)
            self.engine.tick(1)
            process = self.process
            self.engine.start()
            self.engine.shutdown()
            self.assertFalse(self.engine.thread.is_alive())
            address = process.local_humanoid + process.offset('Humanoid', 'Walkspeed')
            self.assertEqual(struct.unpack('<f', process.read(address, 4))[0], 16)

    class ExternalRuntimeTests(unittest.TestCase):

        def test_runtime_metadata_identifies_the_application_build(self):
            with tempfile.TemporaryDirectory() as directory:
                runtime = ExternalRuntime(directory, session='a' * 32)
                try:
                    metadata = config_json((Path(directory) / 'external' / 'runtime.json').read_bytes())
                    self.assertEqual(metadata['build_id'], APP_BUILD_ID)
                    with patch.object(sys, 'platform', 'win32'), patch.object(syntax, 'parent_alive', return_value=True):
                        self.assertEqual(external_runtime(directory)['build_id'], APP_BUILD_ID)
                finally:
                    runtime.close()

        def test_manager_stops_a_stale_companion_before_restarting(self):
            with tempfile.TemporaryDirectory() as directory:
                manager = ExternalManager(directory, Path(__file__))
                stale = {'pid': 1234, 'session': 'a' * 32, 'standalone': False,
                    'build_id': '0' * 64, 'created': time.time()}
                with patch.object(sys, 'platform', 'win32'), \
                    patch.object(syntax, 'external_runtime', return_value=stale), \
                    patch.object(syntax, 'parent_alive', return_value=True):
                    self.assertTrue(manager._running())
                self.assertEqual(manager.stale_pid, 1234)
                self.assertTrue(manager.stop_path.is_file())
                with patch.object(sys, 'platform', 'win32'), \
                    patch.object(syntax, 'external_runtime', return_value={}), \
                    patch.object(syntax, 'parent_alive', return_value=False):
                    self.assertFalse(manager._running())
                self.assertEqual(manager.stale_pid, 0)
                self.assertFalse(manager.stop_path.exists())

        @unittest.skipIf(getattr(sys, 'frozen', False), 'Source file required')
        def test_external_settings_have_no_credits(self):
            import inspect
            source = inspect.getsource(ExternalInterface.__init__)
            self.assertNotIn("label='Credits'", source)
            self.assertGreater(len(EXTERNAL_SOURCES), 0)

        def test_external_preserves_write_preference_on_startup(self):
            from contextlib import nullcontext
            with tempfile.TemporaryDirectory() as directory:
                store = ExternalSettings(directory)
                store.update(enabled=True, acknowledged=True, world={'writes': False})
                with patch.object(sys, 'platform', 'win32'), \
                    patch.object(syntax, 'external_preferences_lock', return_value=nullcontext()), \
                    patch.object(syntax, 'external_windows_api', side_effect=RuntimeError('Test startup')):
                    self.assertEqual(run_external(directory), 1)
                self.assertFalse(store.read()['world']['writes'])

        def test_external_messages_preserve_failure_details(self):
            snapshot = {'state': 'mismatch', 'message': 'External offsets version mismatch'}
            self.assertEqual(external_status_message(snapshot), snapshot['message'])
            self.assertEqual(external_status_message({'state': 'loading'}), 'Waiting for Roblox data')

    class ExternalAssetTests(unittest.TestCase):

        def test_assets_are_verified_and_packaged(self):
            manifest = verify_external_assets(RESOURCES)
            self.assertEqual(manifest['count'], 618)
            self.assertIn('external-assets', ASSETS)

        def test_global_settings_reject_invalid_xml_text(self):
            for value in ('\x00', '\ud800', '\uffff'):
                with self.assertRaises(ValueError):
                    normalize_value('string', value)
            for value in ('2147483648', '-2147483649'):
                with self.assertRaises(ValueError):
                    normalize_value('int', value)
            with self.assertRaises(ValueError):
                normalize_value('float', '1e100')

        def test_utf16_entities_are_rejected(self):
            content = '<!DOCTYPE roblox [<!ENTITY x "value">]><roblox>&x;</roblox>'
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'settings.xml'
                path.write_bytes(content.encode('utf-16'))
                with self.assertRaises(ValueError):
                    GlobalSettingsStore(path).snapshot()

        def test_global_settings_detect_concurrent_changes(self):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'settings.xml'
                path.write_text('<roblox/>', encoding='utf-8')
                store = GlobalSettingsStore(path)
                path, root = store._tree()
                path.write_text('<roblox version="2"/>', encoding='utf-8')
                with self.assertRaises(ValueError):
                    store._write(path, root)
                self.assertIn('version="2"', path.read_text(encoding='utf-8'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows required')
    class ExternalNativeTests(unittest.TestCase):

        def test_native_input_packets_release_partial_click(self):
            controller = ExternalNativeInput()
            self.assertEqual(ctypes.sizeof(controller.native.Input), 40)
            controller.pid = os.getpid()
            with patch.object(syntax, 'external_process_focused', return_value=False):
                self.assertFalse(controller.move(1, 1))
                self.assertFalse(controller.click())
            with patch.object(syntax, 'external_process_focused', return_value=True), \
                patch.object(controller, 'key_down', return_value=False), \
                patch.object(controller.native.user, 'SendInput', side_effect=(1, 1)) as send:
                self.assertFalse(controller.click())
                self.assertEqual(send.call_count, 2)

        def test_native_windows_cannot_activate(self):
            overlay = ExternalOverlay()
            menu = None
            try:
                menu = ExternalMenuWindow(overlay.handle)
                self.assertEqual(menu.handle, overlay.handle)
                self.assertEqual(menu.renderer, menu.handle)
                style = overlay.native.user.GetWindowLongW(overlay.handle, -20)
                self.assertTrue(style & 0x08000000)
                self.assertFalse(style & 0x20)
                self.assertTrue(style & 0x80)
                self.assertFalse(style & 0x40000)
                frame = overlay.native.user.GetWindowLongW(overlay.handle, -16)
                self.assertTrue(frame & 0x80000000)
                self.assertFalse(frame & 0x00CF0000)
                self.assertFalse(style & 0x20301)
                self.assertFalse(overlay.native.user.GetClassLongPtrW(overlay.handle, -26) & 0x60)
                title = ctypes.create_unicode_buffer(128)
                self.assertTrue(overlay.native.user.GetWindowTextW(overlay.handle, title, len(title)))
                self.assertEqual(title.value, 'External')
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_native_menu_tracks_game_rectangle(self):
            overlay = ExternalOverlay()
            menu = None
            try:
                menu = ExternalMenuWindow(overlay.handle)
                for rectangle in ((40, 80, 800, 600), (120, 100, 960, 720)):
                    self.assertTrue(menu.show(True, rectangle=rectangle))
                    actual = wintypes.RECT()
                    self.assertTrue(menu.native.user.GetWindowRect(menu.handle, ctypes.byref(actual)))
                    self.assertEqual((actual.left, actual.top, actual.right - actual.left, actual.bottom - actual.top), rectangle)
                    self.assertEqual(external_window_rect(menu.handle), rectangle)
                    self.assertEqual(menu.rectangle, rectangle)
                self.assertFalse(menu.show(False))
                self.assertIsNone(external_window_rect(menu.handle))
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_native_menu_drag_preserves_focus(self):
            overlay = ExternalOverlay()
            menu = None
            point = [630, 120]

            def cursor(pointer):
                value = ctypes.cast(pointer, ctypes.POINTER(wintypes.POINT)).contents
                value.x, value.y = point
                return True

            try:
                menu = ExternalMenuWindow(overlay.handle)
                menu.show(True, rectangle=(80, 100, 1272, 766), panel=(40, 60, 610, 660))
                menu.drag_armed = True
                user = menu.native.user
                foreground = user.GetForegroundWindow()
                with patch.object(user, 'GetCursorPos', side_effect=cursor), \
                    patch.object(user, 'GetAsyncKeyState', return_value=0x8000) as key:
                    self.assertEqual(menu.procedure(menu.handle, 0x201, 1, (80 << 16) | 550), 0)
                    self.assertEqual(user.GetCapture(), menu.handle)
                    self.assertEqual(user.GetForegroundWindow(), foreground)
                    point[:] = [660, 95]
                    self.assertEqual(menu.drag_position(), (70, 35))
                    key.return_value = 0
                    self.assertEqual(menu.drag_position(), (70, 35))
                    self.assertIsNone(menu.drag)
                    self.assertNotEqual(user.GetCapture(), menu.handle)
                    self.assertEqual(user.GetForegroundWindow(), foreground)
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_native_menu_ignores_held_startup_button(self):
            overlay = ExternalOverlay()
            menu = None
            try:
                menu = ExternalMenuWindow(overlay.handle)
                menu.show(True, rectangle=(40, 60, 610, 660))
                with patch.object(menu.native.user, 'GetAsyncKeyState', return_value=0x8000) as key:
                    menu.poll()
                    menu.procedure(menu.handle, 0x201, 1, (12 << 16) | 100)
                    self.assertIsNone(menu.drag)
                    self.assertFalse(menu.drag_armed)
                    key.return_value = 0
                    menu.poll()
                    self.assertTrue(menu.drag_armed)
                    menu.procedure(menu.handle, 0x201, 1, (12 << 16) | 100)
                    self.assertIsNotNone(menu.drag)
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_native_menu_hiding_cancels_drag(self):
            overlay = ExternalOverlay()
            menu = None
            try:
                menu = ExternalMenuWindow(overlay.handle)
                menu.show(True, rectangle=(80, 100, 610, 660))
                menu.drag = (630, 120, 80, 100)
                menu.native.user.SetCapture(menu.handle)
                self.assertFalse(menu.show(False))
                self.assertIsNone(menu.drag)
                self.assertNotEqual(menu.native.user.GetCapture(), menu.handle)
                self.assertFalse(menu.native.user.IsWindowVisible(menu.handle))
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_native_hidden_menu_rejects_implicit_show(self):
            overlay = ExternalOverlay()
            menu = None
            try:
                menu = ExternalMenuWindow(overlay.handle)
                position = menu.native.WindowPosition()
                position.flags = 0x40
                menu.procedure(menu.handle, 0x46, 0, ctypes.addressof(position))
                self.assertFalse(position.flags & 0x40)
                self.assertTrue(position.flags & 0x10)
                menu.show(True, rectangle=(40, 60, 610, 660))
                position.flags = 0x40
                menu.procedure(menu.handle, 0x46, 0, ctypes.addressof(position))
                self.assertTrue(position.flags & 0x40)
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_native_background_excludes_menu_pixels(self):
            backdrop = ExternalBackdrop()
            gdi, user = backdrop.native.gdi, backdrop.native.user
            user.GetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE]
            user.GetWindowRgn.restype = ctypes.c_int
            gdi.PtInRegion.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_int]
            gdi.PtInRegion.restype = wintypes.BOOL
            region = gdi.CreateRectRgn(0, 0, 0, 0)
            try:
                backdrop.clip((100, 50, 300, 200), (120, 70, 100, 80))
                self.assertTrue(user.GetWindowRgn(backdrop.handle, region))
                self.assertTrue(gdi.PtInRegion(region, 10, 10))
                self.assertFalse(gdi.PtInRegion(region, 60, 50))
                backdrop.clip((100, 50, 300, 200), (250, 150, 100, 80))
                self.assertTrue(user.GetWindowRgn(backdrop.handle, region))
                self.assertTrue(gdi.PtInRegion(region, 60, 50))
                self.assertFalse(gdi.PtInRegion(region, 180, 140))
            finally:
                gdi.DeleteObject(region)
                backdrop.close()

        def test_native_transparency_keeps_color_key(self):
            overlay = ExternalOverlay()
            try:
                user = overlay.native.user
                user.GetLayeredWindowAttributes.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
                    ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(wintypes.DWORD)]
                user.GetLayeredWindowAttributes.restype = wintypes.BOOL
                color, alpha, flags = wintypes.DWORD(), ctypes.c_ubyte(), wintypes.DWORD()
                for opacity in (0.92, 0.55, 1.0):
                    set_opacity(overlay.handle, opacity, 0x030201)
                    self.assertTrue(user.GetLayeredWindowAttributes(overlay.handle, ctypes.byref(color), ctypes.byref(alpha), ctypes.byref(flags)))
                    self.assertEqual(color.value, 0x030201)
                    self.assertEqual(alpha.value, round(opacity * 255))
                    self.assertEqual(flags.value, 3)
            finally:
                overlay.close()

        def test_native_menu_guard_is_thread_local(self):
            overlay = ExternalOverlay()
            menu = None
            try:
                menu = ExternalMenuWindow(overlay.handle)
                self.assertEqual(ctypes.sizeof(menu.native.WindowPosition), 40)
                self.assertEqual(menu.guard(5, overlay.handle, 0), 1)
                self.assertEqual(menu.guard(9, overlay.handle, 0), 1)
                with patch.object(menu.native.user, 'CallNextHookEx', return_value=12) as following:
                    self.assertEqual(menu.guard(5, 0, 0), 12)
                    following.assert_called_once()
                with patch.object(syntax, 'external_process_focused', return_value=False):
                    self.assertTrue(menu.show(True, os.getpid()))
                menu.close()
                self.assertEqual(menu.hook, 0)
                self.assertEqual(menu.original, 0)
            finally:
                if menu:
                    menu.close()
                overlay.close()

        def test_viewport_lookup_falls_back_to_own_windows(self):
            overlay = ExternalOverlay()
            try:
                user = overlay.native.user
                user.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
                user.SetWindowTextW.restype = wintypes.BOOL
                self.assertTrue(user.SetWindowTextW(overlay.handle, VIEWPORT_TITLE))
                with patch.object(user, 'FindWindowW', return_value=0):
                    self.assertEqual(viewport_handle(), overlay.handle)
            finally:
                overlay.close()

        @unittest.skip('Legacy DearPyGUI renderer retired')
        def test_dearpygui_controls_and_icons_construct(self):
            import dearpygui.dearpygui as dpg
            with tempfile.TemporaryDirectory() as directory:
                store = ExternalSettings(directory)
                config = store.update(enabled=True, acknowledged=True, menu_key=117)
                engine = ExternalEngine(directory, config)
                dpg.create_context()
                try:
                    dpg.create_viewport(title=VIEWPORT_TITLE, width=610, height=660)
                    interface = ExternalInterface(dpg, store, engine, RESOURCES, config)
                    self.assertFalse(interface.menu_open)
                    self.assertEqual(dpg.get_value('menu_hint'), 'F6 toggles menu')
                    panel = dpg.get_item_configuration('primary')
                    self.assertEqual(panel['label'], 'External')
                    self.assertFalse(panel['no_title_bar'])
                    self.assertEqual((panel['width'], panel['height']), tuple(config['size']))
                    self.assertEqual(len(interface.themes), 7)
                    self.assertGreaterEqual(len(interface.controls), 70)
                    for tag in ('external_visuals', 'external_combat', 'external_world', 'external_players', 'external_explorer', 'external_settings'):
                        self.assertTrue(dpg.does_item_exist(tag))
                    self.assertFalse(dpg.get_item_configuration('player_spectate')['enabled'])
                    self.assertFalse(dpg.get_item_configuration('player_teleport')['enabled'])
                    self.assertTrue(interface.icon('Workspace'))
                    interface.update(engine.snapshot())
                    self.assertEqual(dpg.get_value('external_summary'), 'Players: 0')
                    self.assertEqual(dpg.get_value('explorer_path'), 'Workspace')
                    self.assertFalse(dpg.get_item_configuration('explorer_select_0')['enabled'])
                    self.assertFalse(dpg.get_item_configuration('explorer_expand_0')['enabled'])
                    self.assertFalse(dpg.does_item_exist('offset_dialog'))
                    self.assertFalse(dpg.does_item_exist('option_max_players'))
                    interface.save('aim.fov', 220)
                    self.assertEqual(store.read()['aim']['fov'], 220)
                finally:
                    dpg.destroy_context()

        @unittest.skip('Legacy DearPyGUI renderer retired')
        def test_dearpygui_first_show_preserves_focus(self):
            import dearpygui.dearpygui as dpg
            native = external_windows_api()
            user = native.user
            user.SetForegroundWindow.argtypes = [wintypes.HWND]
            user.SetForegroundWindow.restype = wintypes.BOOL
            anchor = user.CreateWindowExW(0, 'STATIC', 'Focus target', 0x10CF0000,
                900, 60, 300, 200, None, None, native.kernel.GetModuleHandleW(None), None)
            menu = None
            dpg.create_context()
            try:
                self.assertTrue(anchor)
                self.assertTrue(user.SetForegroundWindow(anchor))
                dpg.create_viewport(title=VIEWPORT_TITLE, width=610, height=660,
                    x_pos=-32000, y_pos=-32000, decorated=False, resizable=False, vsync=False)
                with dpg.window(tag='primary', label=VIEWPORT_TITLE, no_saved_settings=True):
                    dpg.add_checkbox(label='Enabled')
                external_menu_panel(dpg, (610, 660))
                dpg.setup_dearpygui()
                menu = ExternalMenuWindow()
                dpg.show_viewport()
                self.assertEqual(user.GetForegroundWindow(), anchor)
                handle = viewport_handle()
                self.assertTrue(handle)
                show_window(handle, False)
                menu.attach(handle)
                dpg.render_dearpygui_frame()
                self.assertFalse(user.IsWindowVisible(handle))
                for unused in range(2):
                    menu.show(True, rectangle=(60, 90, 610, 660))
                    dpg.render_dearpygui_frame()
                    self.assertEqual(user.GetForegroundWindow(), anchor)
                    self.assertEqual(external_window_rect(handle), (60, 90, 610, 660))
                    menu.show(False)
                    dpg.render_dearpygui_frame()
                    self.assertFalse(user.IsWindowVisible(handle))
                    self.assertEqual(user.GetForegroundWindow(), anchor)
            finally:
                if menu:
                    menu.close()
                dpg.destroy_context()
                if anchor:
                    user.DestroyWindow(anchor)

    class OffsetTests(unittest.TestCase):

        def test_nested_theo_namespace(self):
            document = parse_theo(THEO)
            self.assertEqual(document['flags'], {'First': 8192, 'Second': 8208})
            self.assertEqual(document['layout']['Pointer'], 4352)

        def test_version_mismatch_blocked(self):
            document = parse_theo(THEO)
            self.assertFalse(matches_identity(document, {'version': 'version-0000000000000000'}))
            self.assertFalse(matches_identity(document, {'version': ''}))
            self.assertTrue(matches_identity(document, {'version': document['version']}))

        def test_source_defaults_theo_and_session_cache(self):
            with tempfile.TemporaryDirectory() as directory:
                store = OffsetStore(directory, get=lambda *args, **kwargs: Response(THEO))
                self.assertEqual(store.source, 'theo')
                identity = {'version': 'version-1234567890abcdef'}
                self.assertEqual(len(store.document(identity)['flags']), 2)
                with patch('requests.get', side_effect=syntax.requests.ConnectionError('offline')):
                    cached = store.document(identity)
                self.assertEqual(len(cached['flags']), 2)

        def test_running_version_uses_its_own_flag_header(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(return_value=Response(THEO))
                store = OffsetStore(directory, get=get)
                document = store.document({'version': 'version-1234567890ABCDEF'})
                self.assertEqual(document['version'], 'version-1234567890abcdef')
                self.assertEqual(get.call_args.args[0], THEO_URL)
                get.assert_called_once()
                self.assertTrue((store.directory / 'version-1234567890abcdef.json').is_file())

        def test_process_version_change_selects_an_independent_cache(self):
            changed = THEO.replace('version-1234567890abcdef', 'version-0123456789abcdef').replace('0x2000', '0x3000')
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response(THEO), Response(changed)))
                store = OffsetStore(directory, get=get)
                first = store.document({'version': 'version-1234567890abcdef'})
                second = store.document({'version': 'version-0123456789abcdef'})
                self.assertEqual(first['flags']['First'], 0x2000)
                self.assertEqual(second['flags']['First'], 0x3000)
                self.assertEqual(store.document({'version': first['version']}), first)
                self.assertEqual(get.call_count, 2)
                self.assertEqual({path.stem for path in store.directory.glob('*.json')},
                    {'version-1234567890abcdef', 'version-0123456789abcdef'})

        def test_detected_catalog_uses_process_version(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(return_value=Response(THEO))
                store = OffsetStore(directory, get=get, detect=lambda: {'version': 'version-1234567890abcdef'})
                self.assertEqual(store.document()['flags']['First'], 0x2000)
                self.assertEqual(store.document({'version': 'version-1234567890abcdef'})['flags']['First'], 0x2000)
                self.assertEqual(get.call_count, 1)
                self.assertEqual(get.call_args.args[0], THEO_URL)

        def test_versioned_flags_have_a_session_cache(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response(THEO), requests.ConnectionError('offline')))
                store = OffsetStore(directory, get=get)
                first = store.document({'version': 'version-1234567890abcdef'})
                store._cached.clear()
                self.assertEqual(store.document({'version': first['version']}), first)

        def test_legacy_flags_cache_is_not_used(self):
            with tempfile.TemporaryDirectory() as directory:
                first = parse_theo(THEO)
                atomic_json(Path(directory) / 'offsets' / 'theo.json', first)
                store = OffsetStore(directory, get=Mock(side_effect=requests.ConnectionError('offline')))
                with self.assertRaises(requests.ConnectionError):
                    store.document({'version': first['version']})

        def test_cache_is_not_shared_after_restart(self):
            with tempfile.TemporaryDirectory() as directory:
                store = OffsetStore(directory, get=Mock(return_value=Response(THEO)))
                first = store.document({'version': 'version-1234567890abcdef'})
                restarted = OffsetStore(directory, get=Mock(side_effect=requests.ConnectionError('offline')))
                self.assertNotEqual(store.directory, restarted.directory)
                with self.assertRaises(requests.ConnectionError):
                    restarted.document({'version': first['version']})

        def test_shutdown_cleans_session_cache(self):
            with tempfile.TemporaryDirectory() as directory:
                store = OffsetStore(directory, get=Mock(return_value=Response(THEO)))
                store.document({'version': 'version-1234567890abcdef'})
                root = store.directory.parent
                self.assertTrue(root.is_dir())
                self.assertFalse((Path(directory) / 'offsets').exists())
                store.close()
                self.assertFalse(root.exists())
                with self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                    store.document({'version': 'version-1234567890abcdef'})

        def test_cancelled_flags_do_not_return_warm_catalog_or_version_caches(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(return_value=Response(THEO))
                identity = {'version': 'version-1234567890abcdef'}
                store = OffsetStore(directory, get=get, detect=lambda: identity)
                store.document()
                store.document(identity)
                get.reset_mock()
                store.cancel.set()
                for value in (None, identity):
                    with self.subTest(identity=value), self.assertRaisesRegex(RuntimeError, 'Download cancelled'):
                        store.document(value)
                get.assert_not_called()

        def test_missing_archive_entry_never_fetches_latest_flags(self):
            response = requests.Response()
            response.status_code = 404
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(requests.HTTPError(response=response), Response(THEO)))
                store = OffsetStore(directory, get=get)
                with self.assertRaisesRegex(ValueError, 'Offsets unavailable'):
                    store.document({'version': 'version-1234567890abcdef'})
                self.assertEqual(get.call_count, 1)
                self.assertEqual(get.call_args.args[0], THEO_URL)

        def test_missing_version_does_not_use_unrelated_latest_flags(self):
            response = requests.Response()
            response.status_code = 404
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(requests.HTTPError(response=response), Response(THEO)))
                store = OffsetStore(directory, get=get)
                with self.assertRaisesRegex(ValueError, 'Offsets unavailable for Roblox version-0123456789abcdef'):
                    store.document({'version': 'version-0123456789abcdef'})
                self.assertEqual(store._cached, {})
                self.assertFalse(store.directory.exists())

        def test_unknown_or_invalid_process_version_is_not_guessed(self):
            with tempfile.TemporaryDirectory() as directory:
                get = Mock()
                store = OffsetStore(directory, get=get)
                for version in ('', None, '../version-1234567890abcdef', 'version-unknown'):
                    with self.subTest(version=version), self.assertRaisesRegex(ValueError, 'Roblox version unavailable'):
                        store.document({'version': version})
                get.assert_not_called()

        def test_local_dump_bound_to_exact_image(self):
            process = FixtureProcess()
            document = EDumper(process).dump()
            with tempfile.TemporaryDirectory() as directory:
                store = OffsetStore(directory)
                path = Path(store.save_dump(document))
                self.assertTrue(path.exists())
                self.assertTrue(path.with_suffix('.hpp').exists())
                store.set_source('local')
                self.assertEqual(store.document(process.identity)['flags'], document['flags'])
                with self.assertRaises(ValueError):
                    store.document({**process.identity, 'timestamp': 124})

        def test_invalid_offset_rejected(self):
            with self.assertRaises(ValueError):
                parse_theo(THEO.replace('0x2000', '0xFFFFFFFFFFFFFFFF'))

    class DumperTests(unittest.TestCase):

        def test_ambiguous_layout_not_guessed(self):
            process = FixtureProcess()
            for index in range(len(process.nodes)):
                process.put64(3145728 + index * 256 + 40, process.base_address + 24576 + index * 8)
            self.assertIsNone(EDumper(process).infer_layout(process.head))

        def test_layout_inference_checks_cancellation(self):
            process = FixtureProcess()
            cancel = threading.Event()
            cancel.set()
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                EDumper(process, cancel).infer_layout(process.head)

        def test_real_traversal_and_layout_inference(self):
            process = FixtureProcess()
            result = EDumper(process).dump()
            self.assertEqual(len(result['flags']), 6)
            self.assertEqual(result['layout'], {'Pointer': 4352, 'ToFlag': 48, 'ToValue': 32})
            self.assertIn('LongFlagValueName5', result['flags'])
            self.assertLess(process.read_count, 1000)

        def test_cycle_terminates(self):
            process = FixtureProcess()
            process.put64(process.nodes[-1], process.nodes[2])
            with self.assertRaisesRegex(ValueError, 'Corrupt'):
                list(EDumper(process).walk(process.head))
            with self.assertRaises(ValueError):
                EDumper(process).dump()

        def test_cancellation(self):
            event = threading.Event()
            event.set()
            with self.assertRaisesRegex(RuntimeError, 'cancelled'):
                EDumper(FixtureProcess(), event).dump()

        def test_timeout(self):
            with self.assertRaises(TimeoutError):
                EDumper(FixtureProcess(), timeout=-1).dump()

        def test_process_exit(self):
            process = FixtureProcess()
            process.running = False
            with self.assertRaisesRegex(RuntimeError, 'closed'):
                EDumper(process).dump()

        def test_missing_container_fails(self):
            process = FixtureProcess()
            process.put64(process.base_address + 4352, 0)
            with self.assertRaisesRegex(ValueError, 'unavailable'):
                EDumper(process).dump()

    class WorkerTests(unittest.TestCase):

        def test_manual_mode_waits_for_apply(self):
            self.worker.set_LockF(False)
            self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"50"}'))
            self.worker._tick()
            self.assertIsNone(self.worker._manager)
            self.assertEqual(self.worker.snapshot()['state'], 'pending')
            self.worker.request_apply()
            self.worker._tick()
            injector = self.worker._manager.injector
            self.assertEqual(injector.writes, [(4096, '50')])
            for index in range(20):
                self.worker._tick()
            self.assertEqual(injector.writes, [(4096, '50')])

        def test_manual_edits_wait_for_next_apply(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.worker.set_LockF(False)
            self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"55"}'))
            self.worker._tick()
            self.assertEqual(injector.values[4096], '50')
            self.worker.request_apply()
            self.worker._tick()
            self.assertEqual(injector.values[4096], '55')

        def test_manual_request_waits_for_client(self):
            self.worker.set_LockF(False)
            self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"50"}'))
            self.pids.clear()
            self.worker.request_apply()
            self.worker._tick()
            self.assertIsNone(self.worker._manager)
            self.pids.append(456)
            self.worker._tick()
            self.assertEqual(self.worker._manager.injector.writes, [(4096, '50')])
            self.assertEqual(self.worker._pending_apply, 0)

        def test_fast_exit_pauses_LockF_restart(self):
            self.apply('{"DFIntFirst":"50"}')
            self.pids.clear()
            self.worker._tick()
            self.assertEqual(self.worker.snapshot()['state'], 'paused')
            self.pids.append(456)
            self.worker._tick()
            self.assertIsNone(self.worker._manager)
            self.worker.request_apply()
            self.worker._tick()
            self.assertEqual(self.worker._manager.injector.writes, [(4096, '50')])

        def test_disabling_LockF_during_connection_stops_writes(self):
            def fetch(injector, force=False):
                self.worker.set_LockF(False)
                return True
            self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"50"}'))
            with patch.object(FakeInjector, 'fetch_offsets', fetch):
                self.worker._tick()
            self.assertEqual(FakeInjector.created[-1].writes, [])

        def test_apply_checks_current_values(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            injector.values[4096] = '77'
            self.worker.request_apply()
            self.worker._tick()
            self.assertEqual(injector.values[4096], '50')
            self.assertEqual(len(injector.writes), 2)

        def test_cleanup_failure_closes_handle(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            with patch.object(injector, 'read_flag_at_address', side_effect=RuntimeError('read failed')):
                self.worker._disconnect(restore=True)
            self.assertFalse(injector.is_attached)
            self.assertIsNone(self.worker._manager)

        def test_startup_delay_and_manual_override(self):
            self.worker._settle_seconds = 30
            self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"50"}'))
            self.worker._tick()
            self.assertEqual(self.worker.snapshot()['state'], 'settling')
            self.assertIsNone(self.worker._manager)
            self.worker.request_apply()
            self.worker._tick()
            self.assertEqual(self.worker._manager.injector.writes, [(4096, '50')])

        def test_LockF_disable_interrupts_batch(self):
            write = FakeInjector.write_flag_at_address
            def interrupt(injector, kind, address, value):
                result = write(injector, kind, address, value)
                self.worker.set_LockF(False)
                return result
            with patch.object(FakeInjector, 'write_flag_at_address', interrupt):
                injector = self.apply('{"DFIntFirst":"50","DFIntSecond":"60"}')
            self.assertEqual(injector.writes, [(4096, '50')])
            self.worker.set_LockF(True)
            self.worker._tick()
            self.assertEqual(injector.writes, [(4096, '50'), (8192, '60')])

        def setUp(self):
            self.pids = [123]
            self.worker = syntax.LockFController(lambda message: None, fake_engine(self.pids), platform='win32')

        def tearDown(self):
            self.worker._disconnect(restore=True)

        def apply(self, content):
            self.worker.set_flags(syntax.parse_flags(content))
            self.worker._tick()
            return self.worker._manager.injector

        def test_no_periodic_or_unchanged_writes(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.assertEqual(injector.writes, [(4096, '50')])
            for _ in range(100):
                self.worker._tick()
            self.assertEqual(len(injector.writes), 1)
            self.apply('{"DFIntFirst":"50","DFIntSecond":"60"}')
            self.assertEqual(len(injector.writes), 2)

        def test_disabled_restores_original(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.worker.set_flags([])
            self.worker._tick()
            self.assertEqual(injector.values[4096], '10')
            self.assertFalse(injector.is_attached)

        def test_external_changes_not_overwritten_on_restore(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            injector.values[4096] = '77'
            self.worker.set_flags([])
            self.worker._tick()
            self.assertEqual(injector.values[4096], '77')

        def test_process_exit_no_stale_write(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.pids.clear()
            self.worker._tick()
            self.assertFalse(injector.is_attached)
            self.assertEqual(len(injector.writes), 1)

        def test_string_and_unknown_prefix_never_written(self):
            injector = self.apply('{"FStringFirst":"hi","Second":"12"}')
            self.assertEqual(injector.writes, [])
            self.assertEqual(self.worker.snapshot()['failed'], 2)

        def test_changed_value_writes_once(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.apply('{"DFIntFirst":"55"}')
            self.assertEqual(injector.writes, [(4096, '50'), (4096, '55')])
            self.worker._disconnect(restore=True)
            self.assertEqual(injector.values[4096], '10')

        def test_configuration_disabled_while_connecting_never_written(self):

            def fetch(injector, force=False):
                self.worker.set_flags([])
                return True
            self.worker.set_flags(syntax.parse_flags('{"DFIntFirst":"50"}'))
            with patch.object(FakeInjector, 'fetch_offsets', fetch):
                self.worker._tick()
            injector = FakeInjector.created[-1]
            self.assertEqual(injector.writes, [])
            self.assertFalse(injector.is_attached)

        def test_configuration_disabled_during_scan_never_written(self):
            scan = FakeInjector.scan_live_flags

            def interrupt(injector, names, force_rescan=False):
                result = scan(injector, names, force_rescan)
                self.worker.set_flags([])
                return result
            with patch.object(FakeInjector, 'scan_live_flags', interrupt):
                injector = self.apply('{"DFIntFirst":"50"}')
            self.assertEqual(injector.writes, [])

        def test_external_change_before_verification_is_not_captured_as_our_write(self):
            write = FakeInjector.write_flag_at_address

            def concurrent_write(injector, kind, address, value):
                result = write(injector, kind, address, value)
                injector.values[address] = '77'
                return result
            with patch.object(FakeInjector, 'write_flag_at_address', concurrent_write):
                injector = self.apply('{"DFIntFirst":"50"}')
            self.assertEqual(self.worker.snapshot()['failed'], 1)
            self.worker._disconnect(restore=True)
            self.assertEqual(injector.values[4096], '77')
            self.assertEqual(injector.writes, [(4096, '50')])

        def test_equivalent_value_needs_no_write_or_restore(self):
            injector = self.apply('{"DFIntFirst":"010"}')
            self.assertEqual(injector.writes, [])
            self.worker._disconnect(restore=True)
            self.assertEqual(injector.writes, [])

        def test_unchanged_input_does_not_create_generation(self):
            rows = syntax.parse_flags('{"DFIntFirst":"50"}')
            self.worker.set_flags(rows)
            generation = self.worker._generation
            self.worker.set_flags(rows)
            self.assertEqual(self.worker._generation, generation)

        def test_refresh_forces_running_version_offsets(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            with patch.object(injector, 'fetch_offsets', wraps=injector.fetch_offsets) as fetch:
                self.worker.refresh()
                self.worker._tick()
            fetch.assert_called_once_with(force=True)

        def test_sync_offsets_refreshes_running_version_instead_of_catalog_only(self):
            changed = THEO.replace('0x2000', '0x3000')
            with tempfile.TemporaryDirectory() as directory:
                get = Mock(side_effect=(Response(THEO), Response(changed), Response(changed)))
                store = OffsetStore(directory, get=get, detect=lambda: {'version': 'version-1234567890abcdef'})
                app = types.SimpleNamespace(catalog=OffsetCatalog(store=store), controller=self.worker)

                def fetch(injector, force=False):
                    injector.offsets = store.document({'version': 'version-1234567890abcdef'}, force=force)['flags']
                    return True

                with patch.object(FakeInjector, 'fetch_offsets', fetch):
                    injector = self.apply('{"DFIntFirst":"50"}')
                    injector.values[0x3000] = '30'
                    self.assertTrue(Api.sync_offsets(app)['ok'])
                    self.worker._tick()
                self.assertEqual(injector.offsets['First'], 0x3000)
                self.assertEqual(injector.values[0x2000], '20')
                self.assertEqual(injector.values[0x3000], '50')
                self.assertEqual([call.args[0] for call in get.call_args_list], [THEO_URL, THEO_URL, THEO_URL])

        def test_refresh_restores_previous_values_before_network_failure(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.worker.refresh()
            with patch.object(injector, 'fetch_offsets', side_effect=OSError('offline')):
                with self.assertRaisesRegex(OSError, 'offline'):
                    self.worker._tick()
            self.assertEqual(injector.values[4096], '10')
            self.assertEqual(self.worker._applied_values, {})

        def test_failed_restore_blocks_refresh_and_can_retry_during_cleanup(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            original_write = injector.write_flag_at_address
            restores = []

            def write(kind, address, value):
                if value == '10':
                    restores.append(address)
                    if len(restores) == 1:
                        return False, 'denied'
                return original_write(kind, address, value)

            self.worker.refresh()
            with patch.object(injector, 'write_flag_at_address', write), patch.object(injector, 'fetch_offsets') as fetch:
                with self.assertRaisesRegex(RuntimeError, 'Could not restore previous FFlags'):
                    self.worker._tick()
                fetch.assert_not_called()
                self.assertEqual(injector.values[4096], '50')
                self.assertIn('DFIntFirst', self.worker._originals)
                self.assertIn('DFIntFirst', self.worker._applied_values)
                self.worker._disconnect(restore=True)
            self.assertEqual(restores, [4096, 4096])
            self.assertEqual(injector.values[4096], '10')

        def test_unreadable_restore_blocks_refresh_without_losing_ownership(self):
            injector = self.apply('{"DFIntFirst":"50"}')
            self.worker.refresh()
            with patch.object(injector, 'read_flag_at_address', return_value=None), patch.object(injector, 'fetch_offsets') as fetch:
                with self.assertRaisesRegex(RuntimeError, 'Could not restore previous FFlags'):
                    self.worker._tick()
                fetch.assert_not_called()
                self.assertIn('DFIntFirst', self.worker._originals)
                self.assertIn('DFIntFirst', self.worker._applied_values)
            self.worker._disconnect(restore=True)
            self.assertEqual(injector.values[4096], '10')

        def test_float_readback_compared_at_single_precision(self):
            write = FakeInjector.write_flag_at_address

            def single_precision(injector, kind, address, value):
                result = write(injector, kind, address, value)
                injector.values[address] = syntax.scalar_value(kind, value)
                return result
            with patch.object(FakeInjector, 'write_flag_at_address', single_precision):
                self.apply('{"FFloatFirst":"0.1"}')
            self.assertEqual(self.worker.snapshot()['applied'], 1)

    class ApiTests(unittest.TestCase):

        def _mock_startup(self, result=None):
            mocks = {}
            for name in ('_initialize_desktop', '_prefetch_catalog', '_resolve_offsets', '_rpc_loop', '_start_auto_updates', 'refresh_configs'):
                item = patch.object(self.app, name)
                mocks[name] = item.start()
                self.addCleanup(item.stop)
            item = patch.object(self.app.external, 'start_if_enabled')
            mocks['external'] = item.start()
            self.addCleanup(item.stop)
            item = patch.object(self.app.controller, 'start')
            mocks['controller'] = item.start()
            self.addCleanup(item.stop)
            def check():
                self.app.update = copy.deepcopy(result or {'state': 'current'})
                self.app._notify_update(True)
                self.app._startup_checked.set()
                return {'ok': True}
            item = patch.object(self.app, 'check_updates', side_effect=check)
            mocks['check'] = item.start()
            self.addCleanup(item.stop)
            return mocks

        def test_startup_services_before_checks(self):
            mocks = self._mock_startup()
            events = []
            mocks['_initialize_desktop'].side_effect = lambda: events.append('desktop')
            check = mocks['check'].side_effect
            def checked():
                events.append('updates')
                return check()
            mocks['check'].side_effect = checked
            mocks['controller'].side_effect = lambda: events.append('services')
            self.app._run_startup()
            self.assertEqual(events, ['desktop', 'services', 'updates'])
            self.assertEqual(self.app.get_state()['startup']['state'], 'ready')
            self.assertEqual(self.app.get_state()['startup']['completed'], 4)

        def test_startup_failure_opens_application(self):
            mocks = self._mock_startup({'state': 'error', 'error': 'Offline'})
            with patch.object(self.app._startup_checked, 'wait', side_effect=AssertionError('Unexpected update wait')):
                self.app._run_startup()
            mocks['controller'].assert_called_once()
            self.assertEqual(self.app._startup_state['state'], 'ready')
            self.assertEqual(self.app._startup_state['update_state'], 'error')
            self.assertEqual(self.app.get_state()['startup']['remaining'], 0)

        def test_startup_pending_update_never_waits(self):
            mocks = self._mock_startup()
            mocks['check'].side_effect = None
            with patch.object(self.app._startup_checked, 'wait', side_effect=AssertionError('Unexpected update wait')):
                self.app._run_startup()
            self.assertEqual(self.app._startup_state['state'], 'ready')
            self.assertFalse(self.app._startup_checked.is_set())
            mocks['controller'].assert_called_once()

        def test_continue_after_failed_check_is_idempotent(self):
            mocks = self._mock_startup({'state': 'error', 'error': 'Offline'})
            self.app._run_startup()
            self.assertTrue(self.app.complete_startup()['ok'])
            self.assertTrue(self.app.complete_startup()['ok'])
            self.assertEqual(self.app._startup_state['state'], 'ready')
            mocks['controller'].assert_called_once()

        def test_shutdown_during_check_keeps_services_stopped(self):
            mocks = self._mock_startup()
            mocks['check'].side_effect = self.app.shutdown
            self.app._run_startup()
            self.app._run_startup()
            self.assertTrue(self.app._closing)
            mocks['controller'].assert_called_once()
            mocks['check'].assert_called_once()

        def test_main_window_waits_for_ready(self):
            self.app.window = Mock()
            with patch.object(syntax, 'set_window_layout') as layout, patch.object(self.app, 'apply_menu_opacity', return_value={'ok': True}):
                self.assertFalse(self.app.show_main_window()['ok'])
                layout.assert_not_called()
                self.app._startup_state['state'] = 'ready'
                self.assertTrue(self.app.show_main_window()['ok'])
                self.assertTrue(self.app.show_main_window()['ok'])
                layout.assert_called_once_with(self.app.window, main=True)

        def test_startup_update_preserves_local_readiness(self):
            mocks = self._mock_startup({'state': 'available', 'asset': 'Syntax.exe.zip'})
            self.app._run_startup()
            mocks['controller'].assert_called_once()
            self.assertEqual(self.app._startup_state['state'], 'ready')
            self.assertEqual(self.app.update['state'], 'available')
            self.assertTrue(self.app.complete_startup()['ok'])
            self.assertEqual(self.app._startup_state['state'], 'ready')
            self.app.complete_startup()
            mocks['controller'].assert_called_once()

        def test_background_startup_does_not_prompt(self):
            mocks = self._mock_startup({'state': 'available', 'asset': 'Syntax.exe.zip'})
            self.app._background = True
            self.app._run_startup()
            mocks['controller'].assert_called_once()
            self.assertEqual(self.app._startup_state['state'], 'ready')

        def test_packaged_startup_keeps_update_notice(self):
            mocks = self._mock_startup({'state': 'available', 'asset': 'Syntax.exe.zip'})
            self.assertTrue(self.app.settings.get('auto_update'))
            with patch.object(sys, 'platform', 'win32'), patch.object(sys, 'frozen', True, create=True), \
                    patch.object(self.app, 'install_update', return_value={'ok': True}) as install:
                self.app._run_startup()
            install.assert_not_called()
            mocks['controller'].assert_called_once()
            self.assertEqual(self.app._startup_state['state'], 'ready')
            self.assertEqual(self.app._startup_state['update_state'], 'available')

        def test_startup_update_blocks_continue(self):
            mocks = self._mock_startup()
            self.app.update = {'state': 'downloading'}
            self.assertFalse(self.app.complete_startup()['ok'])
            mocks['controller'].assert_not_called()

        def test_startup_service_failure_not_stuck(self):
            mocks = self._mock_startup()
            mocks['controller'].side_effect = RuntimeError('Start failed')
            self.app._run_startup()
            mocks['refresh_configs'].assert_called_once()
            self.assertEqual(self.app._startup_state['state'], 'ready')

        def test_startup_does_not_restart_after_close(self):
            mocks = self._mock_startup()
            self.app.shutdown()
            self.app._run_startup()
            mocks['_initialize_desktop'].assert_not_called()
            mocks['controller'].assert_not_called()

        def test_update_exception_releases_loading(self):
            with patch.object(syntax, 'check_release', side_effect=RuntimeError('Network failed')):
                self.app.check_updates()
                self.assertTrue(self.app._startup_checked.wait(2))
            self.assertEqual(self.app.update['state'], 'error')

        def test_startup_runs_once(self):
            with patch.object(threading, 'Thread') as thread:
                self.app.start()
                self.app.start()
            self.assertEqual(thread.call_count, 1)
            thread.return_value.start.assert_called_once()

        def test_update_requires_packaged_application(self):
            self.assertFalse(self.app.install_update()['ok'])

        def test_update_without_release_rejected(self):
            with patch.object(sys, 'platform', 'win32'), patch.object(sys, 'frozen', True, create=True):
                self.assertFalse(self.app.install_update()['ok'])
            self.assertFalse(self.app._update_lock.locked())

        def test_failed_download_never_exits_application(self):
            self.app.update = {'state': 'available', 'asset': 'Syntax.exe.zip', 'latest': 'v3.0'}
            done = threading.Event()
            with patch.object(sys, 'platform', 'win32'), patch.object(sys, 'frozen', True, create=True), \
                    patch.object(syntax, 'prepare_update', side_effect=ValueError('Download failed')), \
                    patch.object(self.app.desktop, 'exit') as exit_app, \
                    patch.object(self.app, 'log', side_effect=lambda message: done.set()):
                self.assertTrue(self.app.install_update()['ok'])
                self.assertTrue(done.wait(2))
                exit_app.assert_not_called()
            self.assertEqual(self.app.update['state'], 'error')

        def test_update_exits_only_after_ready(self):
            self.app.update = {'state': 'available', 'asset': 'Syntax.exe.zip', 'latest': 'v3.0'}
            workspace = Path(self.directory.name) / 'helper'
            workspace.mkdir()
            manifest = workspace / 'update.json'
            data = {'token': uuid.uuid4().hex, 'source': str(workspace / 'Syntax.exe'), 'pending': str(workspace / 'pending.exe')}
            done = threading.Event()
            def launch(*args, **kwargs):
                syntax.atomic_json(workspace / 'ready.json', {'state': 'ready', 'token': data['token']})
                return types.SimpleNamespace(poll=lambda: None)
            with patch.object(sys, 'platform', 'win32'), patch.object(sys, 'frozen', True, create=True), \
                    patch.object(syntax, 'prepare_update', return_value=(manifest, data)), \
                    patch.object(subprocess, 'Popen', side_effect=launch), \
                    patch.object(self.app.desktop, 'exit', side_effect=done.set):
                self.assertTrue(self.app.install_update()['ok'])
                self.assertTrue(done.wait(2))
            self.assertEqual(self.app.update['state'], 'restarting')
            self.assertTrue(self.app._installing_update)

        def test_desktop_defaults_enabled(self):
            self.assertTrue(self.app.settings.get('tray'))
            self.assertTrue(self.app.settings.get('startup'))
            self.assertTrue(self.app.settings.get('auto_update'))

        def test_auto_update_default_migrates_missing_key(self):
            self.app.settings.path.write_text(json.dumps({'version': '2.0.0'}))
            self.assertTrue(Settings(self.directory.name).get('auto_update'))

        def test_auto_update_preserves_disabled_preference(self):
            self.app.settings.set('auto_update', False)
            self.assertFalse(Settings(self.directory.name).get('auto_update'))

        def test_auto_update_loop_waits_thirty_seconds(self):
            with patch.object(self.app._auto_update_stop, 'wait', side_effect=(False, False, True)) as wait, \
                patch.object(self.app, '_auto_update_once') as once:
                self.app._auto_update_loop()
            self.assertEqual([call.args for call in wait.call_args_list], [(30,), (30,), (30,)])
            self.assertEqual(once.call_count, 2)

        def test_auto_update_disabled_skips_check(self):
            self.app.settings.set('auto_update', False)
            with patch.object(self.app, 'auto_update_supported', return_value=True), patch.object(self.app, 'check_updates') as check:
                self.assertTrue(self.app._auto_update_once()['skipped'])
            check.assert_not_called()

        def test_update_notifications_target_main_window(self):
            window = Mock()
            window.events.loaded.is_set.return_value = True
            self.app.window = window
            self.app.update = {'state': 'downloading', 'received': 50, 'size': 100}
            self.app._notify_update(True)
            message = window.run_js.call_args.args[0]
            self.assertIn('window.syntaxUpdate', message)
            self.assertIn('"received": 50', message)
            self.app.window = None

        def test_update_notifications_are_throttled(self):
            window = Mock()
            window.events.loaded.is_set.return_value = True
            self.app.window = window
            with patch.object(time, 'monotonic', side_effect=(10, 10.1, 10.4)):
                for index in range(3):
                    self.app._notify_update()
            self.assertEqual(window.run_js.call_count, 2)
            self.app.window = None

        def test_desktop_defaults_migrate_once(self):
            path = self.app.settings.path
            path.write_text(json.dumps({'tray': False, 'startup': False}))
            settings = syntax.Settings(self.directory.name)
            self.assertTrue(settings.get('tray'))
            self.assertTrue(settings.get('startup'))
            settings.set_many({'tray': False, 'startup': False})
            restored = syntax.Settings(self.directory.name)
            self.assertFalse(restored.get('tray'))
            self.assertFalse(restored.get('startup'))

        def test_startup_defaults_register_command(self):
            with patch.object(self.app.desktop, 'start'), patch.object(sys, 'platform', 'win32'):
                self.app._initialize_desktop()
            self.startup_mock.assert_called_once_with(True, Path(__file__))
            restored = syntax.Settings(self.directory.name)
            self.assertTrue(restored.get('startup'))
            self.assertEqual(restored.get('desktop_defaults'), 1)

        def test_startup_failure_updates_preference(self):
            self.startup_mock.side_effect = OSError('registry unavailable')
            with patch.object(self.app.desktop, 'start'), patch.object(sys, 'platform', 'win32'):
                self.app._initialize_desktop()
            self.assertFalse(self.app.settings.get('startup'))
            self.assertTrue(any('Startup failed' in entry['text'] for entry in self.app.logs))

        def test_dark_theme_persists(self):
            self.assertIn('dark', syntax.THEMES)
            self.assertTrue(self.app.save_preferences(True, True, True, theme='dark')['ok'])
            self.assertEqual(syntax.Settings(self.directory.name).get('theme'), 'dark')

        def test_auto_update_checks_available_release(self):
            self.app.settings.data['auto_update'] = True

            def check():
                self.app._startup_checked.clear()
                self.app.update = {'state': 'available'}
                self.app._startup_checked.set()
                return {'ok': True}
            with patch.object(self.app, 'auto_update_supported', return_value=True), \
                    patch.object(self.app, 'check_updates', side_effect=check), \
                    patch.object(self.app, 'install_update', return_value={'ok': True}) as install:
                self.assertTrue(self.app._auto_update_once()['ok'])
            install.assert_called_once()
            self.assertEqual(AUTO_UPDATE_INTERVAL, 30)

        def test_auto_update_toggle_persists(self):
            with patch.object(self.app, 'auto_update_supported', return_value=True):
                result = self.app.save_preferences(True, True, auto_update=True)
            self.assertTrue(result['ok'])
            self.assertTrue(syntax.Settings(self.directory.name).get('auto_update'))

        def test_repository_names_match_json(self):
            expected = json.loads((syntax.RESOURCES / 'configs' / 'presets.json').read_text(encoding='utf-8'))
            presets = self.app.get_presets()['items']
            self.assertEqual([(entry['id'], entry['name']) for entry in presets if entry['builtin']], [(entry['id'], entry['name']) for entry in expected])
            packs = self.app.get_community()['items']
            self.assertTrue(set(entry['id'] for entry in packs).isdisjoint(entry['id'] for entry in presets))

        def test_saved_presets_stay_separate(self):
            self.assertTrue(self.app.save_preset('User sample', '{"FIntExample":"1"}')['ok'])
            items = self.app.get_presets()['items']
            self.assertEqual([entry['name'] for entry in items if not entry['builtin']], ['User sample'])
            self.assertEqual(sum(entry['builtin'] for entry in items), 13)
            self.assertEqual(len(self.app.get_community()['items']), 3)

        def test_preset_controls_follow_resolved_names(self):
            rows = syntax.parse_flags('{"DFIntExample":"1","DFIntSecond":"2"}')
            item = {'id': 'mapped', 'name': 'Mapped', 'builtin': True, 'rows': rows, 'flags': {'Example': '1', 'Second': '2'}, 'controls': {'Example': {'type': 'integer', 'connects_to': 'Second'}}}
            controls = self.app._preset_controls(item, rows)
            self.assertEqual(controls['DFIntExample']['connects_to'], 'DFIntSecond')
            self.app.presets.append(item)
            self.assertTrue(self.app.apply_preset('mapped', {'DFIntExample': '9'})['ok'])
            self.assertEqual({row['name']: row['value'] for row in self.app.rows}, {'DFIntExample': '9', 'DFIntSecond': '9'})

        def test_saved_debloat_preserves_repository(self):
            before = copy.deepcopy(self.app.presets)
            self.app.save_preset('User sample', '{"FIntExample":"1"}')
            self.app.catalog.known_names = frozenset()
            with patch.object(self.app.catalog, 'refresh'):
                result = self.app.debloat_presets()
            self.assertTrue(result['ok'])
            self.assertEqual(result['removed'], 1)
            self.assertEqual([entry for entry in self.app.presets if entry['builtin']], before)
            self.assertEqual(self.app.settings.get('preset_overrides'), {})

        def test_LockF_legacy_preference_migrates(self):
            path = self.app.settings.path
            path.write_text(json.dumps({syntax.LEGACY_LOCKF_KEY: False}))
            settings = syntax.Settings(self.directory.name)
            self.assertFalse(settings.get('LockF'))
            settings.set('theme', 'purple')
            saved = json.loads(path.read_text())
            self.assertFalse(saved['LockF'])
            self.assertNotIn(syntax.LEGACY_LOCKF_KEY, saved)

        def test_LockF_current_key_has_priority(self):
            path = self.app.settings.path
            for current, legacy in ((True, False), (False, True)):
                path.write_text(json.dumps({'LockF': current, syntax.LEGACY_LOCKF_KEY: legacy}))
                settings = syntax.Settings(self.directory.name)
                self.assertEqual(settings.get('LockF'), current)

        def test_LockF_preference_persists(self):
            result = self.app.save_preferences(True, True, True, LockF=False)
            self.assertTrue(result['ok'])
            self.assertFalse(syntax.Settings(self.directory.name).get('LockF'))
            self.assertFalse(self.app.controller._LockF)

        def test_apply_queues_manual_request(self):
            self.app.controller.set_LockF(False)
            self.assertTrue(self.app.apply_flags()['ok'])
            self.assertGreater(self.app.controller._pending_apply, 0)

        def test_ui_bridge_has_only_commands(self):
            import inspect
            bridge = syntax.UiBridge(self.app)
            names = [name for name in dir(bridge) if not name.startswith('_')]
            self.assertEqual(len(names), 62)
            self.assertIn('uninject_flags', names)
            self.assertTrue({'get_lua_runtime', 'load_lua_script', 'save_lua_script', 'lua_external_call', 'unlock_external'} <= set(names))
            self.assertTrue(all(inspect.ismethod(getattr(bridge, name)) for name in names))
            self.assertNotIn('window', names)
            self.assertNotIn('desktop', names)
            self.assertNotIn('shutdown', names)

        def test_version_and_apply_controls(self):
            self.assertEqual(syntax.VERSION, '2.1.0')
            self.assertEqual(syntax.DISPLAY_VERSION, 'v2.1')
            self.assertEqual(syntax.version_key(syntax.VERSION), syntax.version_key(syntax.DISPLAY_VERSION))
            self.assertEqual(self.app.get_state()['version'], syntax.DISPLAY_VERSION)
            html = syntax.render_html()
            self.assertIn('<strong>Syscall</strong>', html)
            self.assertIn('<small>Local Dumper</small>', html)
            self.assertIn("button('Apply', 'apply'", html)
            self.assertIn('data-preference="LockF"', html)
            self.assertNotIn('data-action="inject"', html)
            self.assertNotIn("toggle('in_game_ui', 'Enable In-Game UI')", html)
            self.assertNotIn('id="external-description"', html)
            self.assertIn('id="update-panel"', html)

        def setUp(self):
            self.directory = tempfile.TemporaryDirectory()
            self.startup_patch = patch.object(syntax, 'set_startup')
            self.startup_mock = self.startup_patch.start()
            self.addCleanup(self.startup_patch.stop)
            self.app = syntax.Api(self.directory.name)

        def tearDown(self):
            self.app.shutdown()
            self.directory.cleanup()

        def test_release_presets_all_present(self):
            identifiers = {preset['id'] for preset in self.app.presets}
            self.assertTrue({'black-box', 'sharpening', 'hitbox-sync', 'render-distance', 'remove-textures', 'grey-avatar'} <= identifiers)

        def test_clean_name_gets_authoritative_prefix(self):
            self.app.add_flag('TextureCompositorActiveJobs', '0')
            self.assertEqual(self.app.rows[0]['name'], 'DFIntTextureCompositorActiveJobs')

        def test_unknown_clean_name_paused(self):
            self.app.add_flag('UnlistedThing', '12')
            self.assertFalse(self.app.rows[0]['enabled'])
            self.assertTrue(self.app.rows[0]['needs_type'])

        def test_wrong_known_type_paused(self):
            self.app.add_flag('FFlagCameraFarZPlane', 'true')
            self.assertFalse(self.app.rows[0]['enabled'])
            self.assertTrue(self.app.rows[0]['needs_type'])

        def test_pack_reapply_does_not_duplicate(self):
            for identifier in ('fps', 'potato', 'ping'):
                self.assertTrue(self.app.apply_community(identifier)['ok'])
                count = len(self.app.rows)
                self.assertTrue(self.app.apply_community(identifier)['ok'])
                self.assertEqual(len(self.app.rows), count)
            self.assertEqual(len({row['suffix'] for row in self.app.rows}), len(self.app.rows))

        def test_incremental_state_omits_unchanged_rows(self):
            self.app.set_raw_flags(json.dumps({f'DFIntValue{index}': str(index) for index in range(5000)}))
            first = self.app.get_state()
            second = self.app.get_state(0, first['revision'], first['catalog_revision'], first['status'].get('revision', 0))
            self.assertIsNone(second['rows'])
            self.assertIsNone(second['status'])
            self.assertLess(len(json.dumps(second)), len(json.dumps(first)) / 100)

        def test_preferences_persist_in_one_transaction(self):
            self.assertTrue(self.app.save_preferences(False, False, False, 'ocean', False, False)['ok'])
            self.assertEqual(syntax.Settings(self.directory.name).get('theme'), 'ocean')

        def test_broken_remote_does_not_replace_presets(self):
            before = copy.deepcopy(self.app.presets)
            with self.assertRaises(ValueError):
                self.app._validate_repository_file('configs/presets.json', [{'id': 'bad'}])
            self.assertEqual(self.app.presets, before)

        def test_repository_paths_cannot_escape(self):
            for path in ('../secret.json', 'configs/../../secret.json', '/configs/a.json', 'configs\\a.json'):
                with self.assertRaises(ValueError):
                    config_path(path)

        def test_main_branch_download_matches_bundled(self):
            resources = syntax.RESOURCES

            def get(url, **kwargs):
                name = url.split('/main/', 1)[1]
                return Response((resources / name).read_bytes())
            repository = RepositoryConfigs(resources, self.directory.name, get=get)
            result = repository.refresh(self.app._validate_repository_file)
            self.assertEqual(len(result['files']['configs/presets.json']), 13)
            self.assertTrue((repository.directory / 'snapshot.json').exists())

    class RpcTests(unittest.TestCase):

        def run_rpc(self, processes, enabled=None, fail_update=False, fail_close=False):
            stop = Mock()
            stop.is_set.side_effect = [False] * len(processes) + [True]
            settings = Mock()
            settings.get.side_effect = enabled or [True] * len(processes)
            clients = [Mock(), Mock()]
            if fail_update:
                clients[0].update.side_effect = RuntimeError('Discord disconnected')
            if fail_close:
                clients[0].close.side_effect = RuntimeError('Discord closed')
            constructor = Mock(side_effect=clients)
            app = types.SimpleNamespace(_rpc_stop=stop, settings=settings)
            with patch.dict(sys.modules, {'pypresence': types.SimpleNamespace(Presence=constructor)}), \
                    patch.object(sys, 'platform', 'win32'), \
                    patch.object(syntax, 'find_roblox_processes', side_effect=processes, create=True):
                syntax.Api._rpc_loop(app)
            return clients, constructor

        def test_presence_tracks_roblox_and_buttons(self):
            clients, constructor = self.run_rpc([[], [123], []])
            constructor.assert_called_once_with(syntax.DISCORD_APP_ID)
            updates = [call.kwargs for call in clients[0].update.call_args_list]
            self.assertEqual([value['state'] for value in updates], ['chilling :>', 'Injecting FFlags with Syntax', 'chilling :>'])
            self.assertEqual(updates[0]['details'], 'Syntax ' + syntax.DISPLAY_VERSION)
            self.assertEqual(updates[0]['buttons'], [{'label': 'Discord Server', 'url': 'https://discord.gg/98HWke3zMg'},
                                                   {'label': 'Github Page', 'url': 'https://github.com/Astraliscute/Syntax'}])
            clients[0].close.assert_called_once()

        def test_disabled_presence_never_connects(self):
            clients, constructor = self.run_rpc([[]], enabled=[False])
            constructor.assert_not_called()
            clients[0].update.assert_not_called()

        def test_presence_reconnects_after_disconnect(self):
            clients, constructor = self.run_rpc([[], [123]], fail_update=True)
            self.assertEqual(constructor.call_count, 2)
            self.assertEqual(clients[1].update.call_args.kwargs['state'], 'Injecting FFlags with Syntax')
            clients[0].close.assert_called_once()
            clients[1].close.assert_called_once()

        def test_disabling_presence_tolerates_closed_discord(self):
            clients, constructor = self.run_rpc([[], [], [123]], enabled=[True, False, True], fail_close=True)
            self.assertEqual(constructor.call_count, 2)
            clients[1].update.assert_called_once()
            clients[1].close.assert_called_once()

    class DesktopTests(unittest.TestCase):

        def test_theme_logos_preserve_shape(self):
            from PIL import Image
            with Image.open(syntax.RESOURCES / 'syntax.ico') as original:
                alpha = original.convert('RGBA').getchannel('A').tobytes()
            colors = set()
            for theme in syntax.THEMES:
                image = syntax.theme_image(theme, syntax.RESOURCES)
                self.assertEqual(image.getchannel('A').tobytes(), alpha)
                colors.add(hashlib.sha256(image.tobytes()).hexdigest())
            self.assertEqual(len(colors), 7)

        def test_tray_logo_changes_theme(self):
            app = types.SimpleNamespace(log=lambda message: None)
            desktop = DesktopIntegration(app, syntax.RESOURCES)
            desktop.icon = types.SimpleNamespace(icon=None)
            desktop.set_theme('dark')
            dark = desktop.icon.icon
            self.assertIsNotNone(dark)
            desktop.set_theme('ocean')
            self.assertNotEqual(dark.tobytes(), desktop.icon.icon.tobytes())
            desktop.exiting = True
            last = desktop.icon.icon
            desktop.set_theme('rose')
            self.assertIs(desktop.icon.icon, last)

        def test_shutdown_does_not_restore_or_hide_window(self):

            class Window:

                def show(self):
                    raise AssertionError('Window shown after exit')

                def restore(self):
                    raise AssertionError('Window restored after exit')

                def hide(self):
                    raise AssertionError('Window hidden after exit')
            app = types.SimpleNamespace(window=Window())
            desktop = DesktopIntegration(app, syntax.RESOURCES)
            desktop.stop()
            desktop.restore()
            self.assertFalse(desktop.hide())

        def test_late_tray_setup_does_not_publish_icon_after_exit(self):

            class Icon:
                visible = False
                stopped = False

                def stop(self):
                    self.stopped = True
            desktop = DesktopIntegration(types.SimpleNamespace(), syntax.RESOURCES)
            icon = Icon()
            desktop.stop()
            desktop._setup(icon)
            self.assertTrue(icon.stopped)
            self.assertFalse(icon.visible)
            self.assertFalse(desktop.ready.is_set())

        def test_tray_close_does_not_block_ui_thread(self):
            app = types.SimpleNamespace(settings=types.SimpleNamespace(get=lambda key: True))
            desktop = DesktopIntegration(app, syntax.RESOURCES)
            desktop.icon = object()
            desktop.ready.set()
            desktop.start = lambda: None
            hidden = threading.Event()
            thread_ids = []

            def hide():
                thread_ids.append(threading.get_ident())
                hidden.set()
            desktop.hide = hide
            self.assertFalse(desktop.closing())
            self.assertTrue(hidden.wait(1))
            self.assertNotEqual(thread_ids[0], threading.get_ident())

        def test_explicit_tray_exit_closes_window(self):
            app = types.SimpleNamespace(settings=types.SimpleNamespace(get=lambda key: True))
            desktop = DesktopIntegration(app, syntax.RESOURCES)
            desktop.exiting = True
            self.assertTrue(desktop.closing())

    @unittest.skipUnless(sys.platform == 'win32', 'Win32 ABI test')
    class NativeTests(unittest.TestCase):

        def test_update_waits_for_child_exit(self):
            with tempfile.TemporaryDirectory() as directory:
                child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(0.15)'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    syntax.wait_update_parent(child.pid, Path(directory) / 'cancel', timeout=5)
                finally:
                    child.wait(timeout=5)

        def test_scalar_writes_preserve_adjacent_bytes(self):
            kernel = syntax._k32
            kernel.GetCurrentProcessId.restype = ctypes.c_uint32
            memory = (ctypes.c_ubyte * 16)(*[165] * 16)
            base = ctypes.addressof(memory)
            process = syntax.AdvancedInjector.__new__(syntax.AdvancedInjector)
            process._h_process = kernel.OpenProcess(56 | 1024 | 4096, False, kernel.GetCurrentProcessId())
            self.assertTrue(process._h_process)
            process.read_only = False
            process.is_attached = True
            process.base_address = base
            process.sections = [{'rva': 0, 'size': 16, 'writable': True, 'executable': False}]
            try:
                self.assertTrue(process.write_flag_at_address('log', base, '7')[0])
                self.assertEqual(bytes(memory)[:4], b'\x07\xa5\xa5\xa5')
                self.assertTrue(process.write_flag_at_address('bool', base, 'true')[0])
                self.assertEqual(bytes(memory)[:4], b'\x01\xa5\xa5\xa5')
                self.assertTrue(process.write_flag_at_address('int', base + 4, '42')[0])
                self.assertEqual(bytes(memory)[4:8], struct.pack('<i', 42))
                before = bytes(memory)
                self.assertFalse(process.write_flag_at_address('float', base + 8, 'nan')[0])
                self.assertFalse(process.write_flag_at_address('bool', base, 'invalid')[0])
                self.assertFalse(process.write_flag_at_address('int', base + 1, '1')[0])
                self.assertEqual(bytes(memory), before)
            finally:
                process.close()

        def test_second_instance_notifies_first(self):
            with tempfile.TemporaryDirectory() as directory:
                first = SingleInstance(directory)
                second = None
                try:
                    self.assertTrue(first.primary)
                    notified = threading.Event()
                    first.listen(notified.set)
                    second = SingleInstance(directory)
                    self.assertFalse(second.primary)
                    self.assertTrue(notified.wait(2))
                finally:
                    if second:
                        second.close()
                    first.close()

        def test_process_handle_and_query_abi(self):
            kernel = syntax._k32
            kernel.GetCurrentProcessId.restype = ctypes.c_uint32
            pid = kernel.GetCurrentProcessId()
            process = syntax.AdvancedInjector(pid, lambda message: None, read_only=True)
            try:
                self.assertTrue(process.alive())
                self.assertTrue(process.read(process.base_address, 2) == b'MZ')
                self.assertTrue(process.query_region(process.base_address)['size'] > 0)
                self.assertTrue(process.identity['image_size'] > 0)
                self.assertEqual(ctypes.sizeof(syntax.MEMORY_BASIC_INFORMATION), 48)
                self.assertFalse(process._write_raw(process.base_address, b'X')[0])
            finally:
                process.close()
            self.assertFalse(process.alive())

    class ConfigResponse:

        def __init__(self, content):
            self.content = content if isinstance(content, bytes) else json.dumps(content).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, size):
            yield self.content

    class RepositoryRegressionTests(unittest.TestCase):

        def setUp(self):
            self.temporary = tempfile.TemporaryDirectory()
            self.addCleanup(self.temporary.cleanup)
            self.root = Path(self.temporary.name)
            self.manifest = {'schema': 1, 'presets': 'configs/library.json', 'packs': [{'id': 'sample', 'name': 'Sample', 'file': 'configs/community/sample.json'}]}
            self.preset = {'id': 'sample', 'name': 'Sample', 'flags': {'FIntExample': '2'}, 'controls': {'FIntExample': {'type': 'dropdown', 'options': {'Two': '2'}}}}
            self.files = {'configs/library.json': [self.preset], 'configs/community/sample.json': {'FIntExample': '3'}}

        def get(self, url, **kwargs):
            name = url.split('/', 6)[-1]
            if name == 'configs/manifest.json':
                return ConfigResponse(self.manifest)
            return ConfigResponse(self.files[name])

        def repository(self, get=None):
            return RepositoryConfigs(syntax.RESOURCES, self.root, get=get or self.get)

        def test_manifest_selects_preset_role_for_custom_filename(self):
            store = self.repository()
            snapshot = store.refresh(syntax.Api._validate_repository_file)
            self.assertEqual(snapshot['files']['configs/library.json'][0]['id'], 'sample')
            self.assertEqual(store.load(syntax.Api._validate_repository_file), snapshot)

        def test_optional_packs_default_to_empty_list(self):
            self.manifest.pop('packs')
            snapshot = self.repository().refresh(syntax.Api._validate_repository_file)
            self.assertEqual(snapshot['manifest']['packs'], [])

        def test_invalid_update_preserves_previous_snapshot(self):
            store = self.repository()
            snapshot = store.refresh(syntax.Api._validate_repository_file)
            cache = (store.directory / 'snapshot.json').read_bytes()
            self.preset['controls']['FIntExample']['options'] = {'Broken': []}
            with self.assertRaises(ValueError):
                store.refresh(syntax.Api._validate_repository_file)
            self.assertEqual((store.directory / 'snapshot.json').read_bytes(), cache)
            self.assertEqual(store.load(syntax.Api._validate_repository_file), snapshot)

        def test_bad_cached_controls_fall_back_to_bundled(self):
            self.preset['controls']['FIntExample']['options'] = {'Broken': []}
            store = self.repository()
            store.directory.mkdir()
            (store.directory / 'snapshot.json').write_text(json.dumps({'manifest': self.manifest, 'files': self.files}))
            snapshot = store.load(syntax.Api._validate_repository_file)
            self.assertEqual(snapshot['manifest']['presets'], 'configs/presets.json')

        def test_cache_invalid_unicode_falls_back(self):
            store = self.repository()
            store.directory.mkdir()
            (store.directory / 'snapshot.json').write_bytes(b'\xff')
            self.assertTrue(store.load(syntax.Api._validate_repository_file)['files'])

        def test_cache_excessive_nesting_falls_back(self):
            store = self.repository()
            store.directory.mkdir()
            (store.directory / 'snapshot.json').write_text('[' * 2000 + '0' + ']' * 2000)
            self.assertTrue(store.load(syntax.Api._validate_repository_file)['files'])

        def test_duplicate_json_keys_rejected(self):
            with self.assertRaises(ValueError):
                config_json('{"schema":1,"schema":2}')

        def test_non_finite_json_numbers_rejected(self):
            for constant in ('NaN', 'Infinity', '-Infinity'):
                with self.subTest(constant=constant), self.assertRaises(ValueError):
                    config_json('{"value":' + constant + '}')

        def test_manifest_metadata_cannot_override_pack_rows(self):
            self.manifest['packs'][0].update(rows=['invalid'], flags='invalid')
            pack = validate_manifest(self.manifest)['packs'][0]
            self.assertNotIn('rows', pack)
            self.assertNotIn('flags', pack)

        def test_invalid_manifest_types_rejected(self):
            for field, value in (('schema', True), ('presets', None), ('packs', None)):
                manifest = {**self.manifest, field: value}
                with self.subTest(field=field), self.assertRaises(ValueError):
                    validate_manifest(manifest)
            for field, value in (('id', 1), ('name', ''), ('description', []), ('file', 'configs/library.json')):
                manifest = {**self.manifest, 'packs': [{**self.manifest['packs'][0], field: value}]}
                with self.subTest(field=field), self.assertRaises(ValueError):
                    validate_manifest(manifest)

        def test_invalid_control_values_and_ids_rejected(self):
            for control in ({'type': 'dropdown', 'options': {}}, {'type': 'dropdown', 'options': {'Bad': 'not-an-int'}}, {'type': 'integer', 'connects_to': []}, {'type': 'button', 'label': []}):
                preset = {**self.preset, 'controls': {'FIntExample': control}}
                with self.subTest(control=control), self.assertRaises(ValueError):
                    syntax.Api._validate_repository_file('configs/presets.json', [preset])
            with self.assertRaises(ValueError):
                syntax.Api._validate_repository_file('configs/presets.json', [{**self.preset, 'id': 1}])

        def test_path_rejects_traversal_url_syntax_and_windows_streams(self):
            for name in ('configs/../a.json', 'configs//a.json', 'configs/./a.json', 'configs/a.json?x', 'configs/a.json#x', 'configs/a%2f.json', 'configs/a:b.json', 'configs/a./b.json', 'configs/a\\b.json', None):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    config_path(name)

        def test_master_used_when_main_is_missing(self):
            calls = []

            def get(url, **kwargs):
                calls.append(url)
                if '/main/' in url:
                    raise OSError('missing branch')
                return self.get(url, **kwargs)
            store = self.repository(get)
            self.assertTrue(store.refresh(syntax.Api._validate_repository_file)['files'])
            self.assertEqual(store.branch, 'master')
            self.assertTrue(any(('/Astraliscute/Syntax/main/' in url for url in calls)))

        def test_pre_cancelled_refresh_opens_no_connections(self):
            store = self.repository(get=lambda *args, **kwargs: self.fail('connection opened'))
            store.cancel.set()
            with self.assertRaises(ValueError):
                store.refresh(syntax.Api._validate_repository_file)
            self.assertFalse((store.directory / 'snapshot.json').exists())

        def test_timeout_budget_is_shared_by_files(self):

            def get(*args, **kwargs):
                return ConfigResponse(self.manifest)
            store = self.repository(get)
            with patch.object(time, 'monotonic', side_effect=[0, 0, 0, 31, 31, 31]):
                with self.assertRaises(ValueError):
                    store.refresh(syntax.Api._validate_repository_file)
            self.assertFalse((store.directory / 'snapshot.json').exists())

        def test_download_limits_and_cancellation(self):
            get = lambda *args, **kwargs: ConfigResponse(b'12345')
            with self.assertRaises(ValueError):
                download('https://example.invalid', get, limit=4)
            event = threading.Event()
            event.set()
            with self.assertRaises(RuntimeError):
                download('https://example.invalid', lambda *args, **kwargs: self.fail('connection opened'), event)

    class EditorRegressionTests(unittest.TestCase):

        def setUp(self):
            self.temporary = tempfile.TemporaryDirectory()
            self.addCleanup(self.temporary.cleanup)
            startup_patch = patch.object(syntax, 'set_startup')
            startup_patch.start()
            self.addCleanup(startup_patch.stop)
            self.app = syntax.Api(self.temporary.name)
            self.addCleanup(self.app.shutdown)

        def test_profile_edit_export_and_reload_without_network(self):
            with patch('requests.get', side_effect=AssertionError('unexpected network request')):
                self.assertTrue(self.app.add_flag('FIntExample', '42')['ok'])
                exported = self.app.get_raw_flags()['content']
                self.assertEqual(json.loads(exported), {'FIntExample': '42'})
                restored = syntax.Settings(self.temporary.name).get('f')
                self.assertEqual(restored[0]['value'], '42')

        def test_community_apply_only_modifies_profile(self):
            self.assertTrue(self.app.apply_community('fps')['ok'])
            self.assertEqual(self.app.controller.snapshot()['applied'], 0)
            self.assertEqual(self.app.controller.snapshot()['pid'], 0)

        def test_community_and_presets_report_both_revisions(self):
            for result in (self.app.get_community(), self.app.get_presets()):
                self.assertEqual(result['revision'], self.app.preset_revision)
                self.assertEqual(result['catalog_revision'], self.app.catalog.revision)

        def test_unchanged_repository_does_not_rebuild_library(self):
            revision = self.app.preset_revision
            self.assertFalse(self.app._install_repository(self.app._repository_snapshot))
            self.assertEqual(self.app.preset_revision, revision)

        def test_corrupt_prefix_cache_never_prevents_startup(self):
            root = Path(self.temporary.name)
            for value in ([], None, 'invalid', {'prefixes': [], 'created': []}):
                with self.subTest(value=value):
                    (root / 'prefixes.json').write_text(json.dumps(value))
                    self.assertTrue(PrefixCatalog(syntax.RESOURCES, root).mapping)

        def test_deeply_nested_import_returns_error(self):
            result = self.app.set_raw_flags('[' * 2000 + '0' + ']' * 2000)
            self.assertFalse(result['ok'])

        def test_import_count_rejected_before_row_allocation(self):
            content = json.dumps({f'FIntExample{index}': '1' for index in range(syntax.MAX_FLAGS + 1)})
            with patch.object(syntax, 'normalize_flag', side_effect=AssertionError('oversized import normalized')):
                with self.assertRaisesRegex(ValueError, 'Maximum'):
                    syntax.parse_flags(content)

        def test_failed_settings_write_retains_old_file_and_removes_temporary(self):
            self.app.settings.set('theme', 'purple')
            before = self.app.settings.path.read_bytes()
            with patch.object(os, 'replace', side_effect=OSError('disk error')):
                self.assertFalse(self.app.save_preferences(True, True, True, 'ocean', False, False)['ok'])
            self.assertEqual(self.app.settings.path.read_bytes(), before)
            self.assertFalse(self.app.settings.path.with_suffix('.json.tmp').exists())

        def test_malformed_optional_settings_do_not_discard_flags(self):
            path = Path(self.temporary.name) / 'status.json'
            path.write_text(json.dumps({'f': {'FIntExample': '42'}, 'saved_presets': {}, 'preset_overrides': []}))
            settings = syntax.Settings(self.temporary.name)
            self.assertFalse(settings.load_error)
            self.assertEqual(settings.get('f')[0]['value'], '42')

    class UpdateTests(unittest.TestCase):

        def setUp(self):
            self.temporary = tempfile.TemporaryDirectory()
            self.addCleanup(self.temporary.cleanup)
            self.root = Path(self.temporary.name)
            self.directory = self.root / 'data'
            self.workspace = self.directory / 'updates' / uuid.uuid4().hex
            self.workspace.mkdir(parents=True)
            app = self.root / 'app'
            app.mkdir()
            self.target = app / syntax.EXECUTABLE_NAME
            self.source = self.workspace / syntax.EXECUTABLE_NAME
            self.pending = app / 'Syntax-update-test.exe'
            self.backup = app / 'Syntax-backup-test.bak'
            self.old = self.pe(b'old')
            self.new = self.pe(b'new')
            self.archive = self.zip_image(self.new)
            self.target.write_bytes(self.old)
            self.source.write_bytes(self.new)
            self.pending.write_bytes(self.new)
            self.manifest = self.workspace / 'update.json'
            self.data = {'schema': 1, 'pid': os.getpid() + 12345, 'token': uuid.uuid4().hex,
                         'version': syntax.VERSION, 'current': '0.0.0', 'source': str(self.source),
                         'target': str(self.target), 'pending': str(self.pending), 'backup': str(self.backup),
                         'size': len(self.new), 'sha256': hashlib.sha256(self.new).hexdigest(),
                         'previous': hashlib.sha256(self.old).hexdigest()}
            syntax.atomic_json(self.manifest, self.data)
            tag = f'v{syntax.version_key(syntax.VERSION)[0] + 1}.0.0'
            self.release = {'tag_name': tag, 'html_url': 'https://github.com/Astraliscute/Syntax/releases/tag/' + tag,
                            'draft': False, 'prerelease': False, 'assets': [
                                 {'name': 'Syntax.exe.zip', 'state': 'uploaded', 'size': len(self.archive),
                                  'digest': 'sha256:' + hashlib.sha256(self.archive).hexdigest(),
                                  'browser_download_url': 'https://github.com/Astraliscute/Syntax/releases/download/' + tag + '/Syntax.exe.zip'}]}

        @staticmethod
        def zip_image(body, name='Syntax.exe', compression=zipfile.ZIP_DEFLATED):
            output = io.BytesIO()
            with zipfile.ZipFile(output, 'w', compression=compression) as archive:
                archive.writestr(name, body)
            return output.getvalue()

        @staticmethod
        def pe(marker):
            data = bytearray(512)
            data[:2] = b'MZ'
            struct.pack_into('<I', data, 60, 128)
            data[128:132] = b'PE\0\0'
            struct.pack_into('<H', data, 132, 0x8664)
            struct.pack_into('<H', data, 152, 0x20B)
            data[400:400 + len(marker)] = marker
            return bytes(data)

        def response(self, document=None, body=None, status=200):
            class Reply:
                status_code = status
                url = 'https://release-assets.githubusercontent.com/update'
                closed = False

                def json(inner):
                    return copy.deepcopy(document)

                def close(inner):
                    inner.closed = True

                def __enter__(inner):
                    return inner

                def __exit__(inner, *arguments):
                    inner.close()

                def raise_for_status(inner):
                    if status >= 400:
                        raise requests.HTTPError('Request failed')

                def iter_content(inner, size):
                    yield self.archive if body is None else body
            return Reply()

        def metadata(self, document=None):
            reply = self.response(self.release if document is None else document)
            result = syntax.check_release('Astraliscute', 'Syntax', get=lambda *args, **kwargs: reply)
            self.assertTrue(reply.closed)
            return result

        def finish(self, wait=None, launch=None):
            return syntax.finish_update(self.manifest, self.directory, wait=wait or (lambda *args: None), launch=launch or (lambda path: None))

        def test_release_prefix_tags_supported(self):
            self.assertEqual(syntax.version_key('Release1.1'), (1, 1, 0))
            self.assertEqual(syntax.version_key('release-2.3.4'), (2, 3, 4))
            self.assertEqual(syntax.version_key('v2.1'), (2, 1, 0))
            with self.assertRaises(ValueError):
                syntax.version_key('unknown')

        def test_release_tags_drop_display_prefix(self):
            self.assertEqual(release_version(VERSION), '2.1')
            self.assertEqual(release_version('v2.1'), '2.1')
            self.assertEqual(release_version('v2.1.3'), '2.1.3')
            self.release['tag_name'] = '2.1'
            self.release['assets'][0]['browser_download_url'] = 'https://github.com/Astraliscute/Syntax/releases/download/2.1/Syntax.exe.zip'
            result = self.metadata()
            self.assertEqual(result['state'], 'current')
            self.assertEqual(result['latest'], '2.1')
            self.assertIn('/download/2.1/', result['download'])

        def test_exact_asset_selected(self):
            self.release['assets'].insert(0, {'name': 'Syntax.exe'})
            result = self.metadata()
            self.assertEqual(result['state'], 'available')
            self.assertEqual(result['asset'], 'Syntax.exe.zip')
            self.assertTrue(result['download'].endswith('/Syntax.exe.zip'))
            self.assertEqual(result['size'], len(self.archive))

        def test_missing_or_lowercase_asset_rejected(self):
            for name in ('syntax.exe.zip', 'Syntax.exe', 'Syntax.1.1.exe.zip', 'Other.exe.zip'):
                self.release['assets'][0]['name'] = name
                result = self.metadata()
                self.assertEqual(result['state'], 'missing_asset')
                self.assertFalse(result['download'])

        def test_latest_endpoint_used(self):
            calls = []
            def get(url, **kwargs):
                calls.append(url)
                return self.response(self.release)
            syntax.check_release('Astraliscute', 'Syntax', get=get)
            self.assertEqual(calls, ['https://api.github.com/repos/Astraliscute/Syntax/releases/latest'])

        def test_release_without_update_is_current(self):
            for tag in (syntax.VERSION, 'Release1.1'):
                self.release['tag_name'] = tag
                self.release['assets'][0]['browser_download_url'] = 'https://github.com/Astraliscute/Syntax/releases/download/' + tag + '/Syntax.exe.zip'
                self.assertEqual(self.metadata()['state'], 'current')

        def test_foreign_asset_url_rejected(self):
            self.release['assets'][0]['browser_download_url'] = 'https://example.invalid/Syntax.exe.zip'
            self.assertEqual(self.metadata()['state'], 'error')

        def test_duplicate_asset_rejected(self):
            self.release['assets'].append(copy.deepcopy(self.release['assets'][0]))
            self.assertEqual(self.metadata()['state'], 'error')

        def test_draft_and_prerelease_rejected(self):
            for key in ('draft', 'prerelease'):
                document = copy.deepcopy(self.release)
                document[key] = True
                self.assertEqual(self.metadata(document)['state'], 'error')

        def test_asset_size_and_digest_validated(self):
            for value in (0, True, syntax.MAX_UPDATE_BYTES + 1):
                document = copy.deepcopy(self.release)
                document['assets'][0]['size'] = value
                self.assertEqual(self.metadata(document)['state'], 'error')
            self.release['assets'][0]['digest'] = 'invalid'
            self.assertEqual(self.metadata()['state'], 'error')

        def test_rate_limit_and_missing_release(self):
            for status, expected in ((404, 'no_release'), (403, 'error'), (429, 'error')):
                reply = self.response(status=status)
                result = syntax.check_release('Astraliscute', 'Syntax', get=lambda *args, **kwargs: reply)
                self.assertEqual(result['state'], expected)
                self.assertTrue(reply.closed)

        def test_download_verified_before_install(self):
            release = self.metadata()
            destination = self.root / 'Syntax.exe.zip.bak'
            progress = []
            digest = syntax.download_update(release, destination, threading.Event(), lambda done, total: progress.append((done, total)), get=lambda *args, **kwargs: self.response())
            self.assertEqual(digest, hashlib.sha256(self.archive).hexdigest())
            self.assertEqual(destination.read_bytes(), self.archive)
            self.assertEqual(self.target.read_bytes(), self.old)
            self.assertEqual(progress[-1], (len(self.archive), len(self.archive)))

        def test_download_checksum_failure_preserves_application(self):
            release = self.metadata()
            release['sha256'] = '0' * 64
            destination = self.root / 'download.exe'
            with self.assertRaises(ValueError):
                syntax.download_update(release, destination, threading.Event(), get=lambda *args, **kwargs: self.response())
            self.assertFalse(destination.exists())
            self.assertEqual(self.target.read_bytes(), self.old)

        def test_partial_and_oversized_download_removed(self):
            for body in (self.archive[:-1], self.archive + b'x'):
                destination = self.root / 'download.exe'
                with self.assertRaises(ValueError):
                    syntax.download_update(self.metadata(), destination, threading.Event(), get=lambda *args, **kwargs: self.response(body=body))
                self.assertFalse(destination.exists())

        def test_existing_download_not_deleted(self):
            destination = self.root / 'download.exe'
            destination.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):
                syntax.download_update(self.metadata(), destination, threading.Event(), get=lambda *args, **kwargs: self.response())
            self.assertEqual(destination.read_bytes(), b'keep')

        def test_download_cancellation_opens_no_connection(self):
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(RuntimeError):
                syntax.download_update(self.metadata(), self.root / 'download.exe', cancel, get=lambda *args, **kwargs: self.fail('Unexpected connection'))

        def test_html_and_wrong_architecture_rejected(self):
            invalid = self.root / 'invalid.exe'
            invalid.write_bytes(b'<html>' + bytes(506))
            with self.assertRaises(ValueError):
                syntax.executable_digest(invalid)
            data = bytearray(self.new)
            struct.pack_into('<H', data, 132, 0x14C)
            invalid.write_bytes(data)
            with self.assertRaises(ValueError):
                syntax.executable_digest(invalid)

        def test_preparation_does_not_replace_running_application(self):
            archive = self.target.with_name('Syntax.exe.zip.bak')
            reply = self.response()
            def chunks(size):
                self.assertTrue(archive.is_file())
                self.assertEqual(self.target.read_bytes(), self.old)
                yield self.archive
            reply.iter_content = chunks
            manifest, data = syntax.prepare_update(self.metadata(), self.target, self.directory, threading.Event(), get=lambda *args, **kwargs: reply)
            self.assertTrue(manifest.is_file())
            self.assertEqual(Path(data['source']).name, 'Syntax.exe')
            self.assertEqual(Path(data['pending']).read_bytes(), self.new)
            self.assertEqual(data['size'], len(self.new))
            self.assertEqual(data['sha256'], hashlib.sha256(self.new).hexdigest())
            self.assertEqual(self.target.read_bytes(), self.old)
            self.assertFalse(archive.exists())

        def test_archive_rejects_unsafe_member_names(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            for name in ('../Syntax.exe', '/Syntax.exe', 'folder/Syntax.exe', 'folder\\Syntax.exe', 'syntax.exe', 'Syntax.exe:stream'):
                with self.subTest(name=name):
                    archive.write_bytes(self.zip_image(self.new, name))
                    with self.assertRaises(ValueError):
                        syntax.extract_update_archive(archive, output, threading.Event())
                    self.assertFalse(output.exists())

        def test_archive_rejects_extra_members(self):
            archive = self.root / 'update.zip'
            archive.write_bytes(self.archive)
            with zipfile.ZipFile(archive, 'a') as package:
                package.writestr('Other.exe', self.new)
            output = self.root / 'extracted.exe'
            with self.assertRaises(ValueError):
                syntax.extract_update_archive(archive, output, threading.Event())
            self.assertFalse(output.exists())

        def test_archive_rejects_symlinks_and_encryption(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            entry = zipfile.ZipInfo('Syntax.exe')
            entry.create_system = 3
            entry.external_attr = 0o120777 << 16
            linked = self.zip_image(self.new, entry)
            encrypted = bytearray(self.archive)
            offset = encrypted.index(b'PK\x01\x02')
            struct.pack_into('<H', encrypted, offset + 8, 1)
            for body in (linked, encrypted):
                archive.write_bytes(body)
                with self.assertRaises(ValueError):
                    syntax.extract_update_archive(archive, output, threading.Event())
                self.assertFalse(output.exists())

        def test_archive_rejects_excessive_expanded_size(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            body = bytearray(self.archive)
            offset = body.index(b'PK\x01\x02')
            struct.pack_into('<I', body, offset + 24, syntax.MAX_UPDATE_BYTES + 1)
            archive.write_bytes(body)
            with self.assertRaises(ValueError):
                syntax.extract_update_archive(archive, output, threading.Event())
            self.assertFalse(output.exists())

        def test_archive_rejects_corrupt_crc(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            body = self.zip_image(self.new, compression=zipfile.ZIP_STORED).replace(b'new', b'bad', 1)
            archive.write_bytes(body)
            with self.assertRaises(zipfile.BadZipFile):
                syntax.extract_update_archive(archive, output, threading.Event())
            self.assertFalse(output.exists())

        def test_archive_validates_executable_contents(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            wrong = bytearray(self.new)
            struct.pack_into('<H', wrong, 132, 0x14C)
            for body in (b'<html>' + bytes(506), wrong):
                archive.write_bytes(self.zip_image(body))
                with self.assertRaises(ValueError):
                    syntax.extract_update_archive(archive, output, threading.Event())
                self.assertFalse(output.exists())

        def test_archive_extraction_cancellation_removes_output(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            archive.write_bytes(self.archive)
            cancel = Mock()
            cancel.is_set.side_effect = [False, False, True]
            with self.assertRaises(RuntimeError):
                syntax.extract_update_archive(archive, output, cancel)
            self.assertFalse(output.exists())

        def test_archive_extraction_timeout_removes_output(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            archive.write_bytes(self.archive)
            with patch.object(time, 'monotonic', side_effect=[0, 61]):
                with self.assertRaises(TimeoutError):
                    syntax.extract_update_archive(archive, output, threading.Event())
            self.assertFalse(output.exists())

        def test_archive_existing_destination_preserved(self):
            archive = self.root / 'update.zip'
            output = self.root / 'extracted.exe'
            archive.write_bytes(self.archive)
            output.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):
                syntax.extract_update_archive(archive, output, threading.Event())
            self.assertEqual(output.read_bytes(), b'keep')

        def test_preparation_preserves_existing_archive(self):
            archive = self.target.with_name('Syntax.exe.zip.bak')
            archive.write_bytes(b'keep')
            with self.assertRaises(FileExistsError):
                syntax.prepare_update(self.metadata(), self.target, self.directory, threading.Event(), get=lambda *args, **kwargs: self.response())
            self.assertEqual(archive.read_bytes(), b'keep')
            self.assertEqual(self.target.read_bytes(), self.old)

        def test_corrupt_archive_never_replaces_application(self):
            body = b'<html>' + bytes(506)
            before = set(self.target.parent.glob('Syntax-update-*'))
            self.release['assets'][0].update(size=len(body), digest='sha256:' + hashlib.sha256(body).hexdigest())
            with self.assertRaises(zipfile.BadZipFile):
                syntax.prepare_update(self.metadata(), self.target, self.directory, threading.Event(), get=lambda *args, **kwargs: self.response(body=body))
            self.assertEqual(self.target.read_bytes(), self.old)
            self.assertFalse(self.target.with_name('Syntax.exe.zip.bak').exists())
            self.assertEqual(set(self.target.parent.glob('Syntax-update-*')), before)
            self.assertEqual(self.pending.read_bytes(), self.new)

        def test_download_without_optional_digest(self):
            self.release['assets'][0].pop('digest')
            destination = self.root / 'update.zip'
            digest = syntax.download_update(self.metadata(), destination, threading.Event(), get=lambda *args, **kwargs: self.response())
            self.assertEqual(digest, hashlib.sha256(self.archive).hexdigest())
            self.assertEqual(destination.read_bytes(), self.archive)

        def test_install_waits_then_replaces(self):
            events = []
            def wait(*args):
                self.assertEqual(self.target.read_bytes(), self.old)
                self.assertEqual(json.loads((self.workspace / 'ready.json').read_text())['state'], 'ready')
                events.append('wait')
            def launch(path):
                self.assertEqual(path.read_bytes(), self.new)
                events.append('launch')
            self.assertEqual(self.finish(wait, launch), 0)
            self.assertEqual(events, ['wait', 'launch'])
            self.assertEqual(self.target.read_bytes(), self.new)
            self.assertFalse(self.backup.exists())

        def test_failed_replace_rolls_back(self):
            replace = syntax.replace_update_file
            alias = self.pending.parent / '..' / self.pending.parent.name / self.pending.name
            for pending in (self.pending, alias):
                with self.subTest(pending=str(pending)):
                    self.pending.write_bytes(self.new)
                    launches = []
                    def fail(source, target):
                        if Path(source).resolve() == pending.resolve():
                            raise OSError('Copy failed')
                        return replace(source, target)
                    with patch.object(syntax, 'replace_update_file', side_effect=fail) as replaced:
                        self.assertEqual(self.finish(launch=lambda path: launches.append(path.read_bytes())), 1)
                    self.assertEqual(replaced.call_count, 3)
                    self.assertEqual(self.target.read_bytes(), self.old)
                    self.assertEqual(launches, [self.old])
                    self.assertFalse(self.backup.exists())
                    self.assertFalse(self.pending.exists())

        def test_failed_restart_rolls_back(self):
            calls = []
            def launch(path):
                calls.append(path.read_bytes())
                if len(calls) == 1:
                    raise OSError('Restart failed')
            self.assertEqual(self.finish(launch=launch), 1)
            self.assertEqual(calls, [self.new, self.old])
            self.assertEqual(self.target.read_bytes(), self.old)

        def test_exit_timeout_preserves_application(self):
            def wait(*args):
                raise TimeoutError('Parent still running')
            launches = []
            self.assertEqual(self.finish(wait, launches.append), 1)
            self.assertEqual(self.target.read_bytes(), self.old)
            self.assertFalse(launches)

        def test_tampered_pending_does_not_exit_application(self):
            self.pending.write_bytes(self.old)
            calls = []
            self.assertEqual(self.finish(lambda *args: calls.append(True)), 1)
            self.assertFalse(calls)
            self.assertEqual(self.target.read_bytes(), self.old)

        def test_manifest_version_must_match_helper(self):
            self.data['version'] = '999.0.0'
            syntax.atomic_json(self.manifest, self.data)
            self.assertEqual(self.finish(), 1)
            self.assertEqual(self.target.read_bytes(), self.old)

        def test_manifest_outside_workspace_rejected(self):
            path = self.root / 'update.json'
            syntax.atomic_json(path, self.data)
            with self.assertRaises(ValueError):
                syntax.read_update_manifest(path, self.directory)

        def test_binary_filename_contract(self):
            self.assertEqual(syntax.EXECUTABLE_NAME, 'Syntax.exe')
            self.assertEqual(syntax.UPDATE_ARCHIVE_NAME, 'Syntax.exe.zip')

    class SourceShapeTests(unittest.TestCase):

        @unittest.skipIf(getattr(sys, 'frozen', False), 'Source file required')
        def test_source_format(self):
            check_python_source((ROOT / 'main.py').read_text(encoding='utf-8'))

        def test_python_sources_use_single_application_module(self):
            self.assertEqual(SOURCES, ('main.py',))
            self.assertIsNone(syntax.__doc__)
            self.assertEqual(VIEWPORT_TITLE, 'External')
            self.assertEqual(APP_NAME, 'Syntax')
    suite = unittest.TestSuite((unittest.defaultTestLoader.loadTestsFromTestCase(case) for case in (ValidationTests, FeatureModuleTests, ExternalConsentTests, ExternalProfileTests, ExternalUiTests, ExternalGeometryTests, ExternalMemoryTests, ExternalExplorerTests, ExternalEngineTests, ExternalRuntimeTests, ExternalAssetTests, ExternalNativeTests, OffsetTests, DumperTests, WorkerTests, ApiTests, RpcTests, DesktopTests, NativeTests, RepositoryRegressionTests, EditorRegressionTests, UpdateTests, SourceShapeTests)))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1
if __name__ == '__main__':
    if '--external-companion' in sys.argv:
        index = sys.argv.index('--external-companion')
        try:
            directory, parent, stop = sys.argv[index + 1:index + 4]
            if not directory or not stop:
                raise ValueError('Invalid external arguments')
            parent = int(parent)
        except (ValueError, TypeError):
            raise SystemExit(1)
        raise SystemExit(run_external(directory, parent, stop))
    elif '--finish-update' in sys.argv:
        index = sys.argv.index('--finish-update')
        raise SystemExit(finish_update(sys.argv[index + 1]))
    elif '--build' in sys.argv:
        build_windows()
    elif '--check' in sys.argv:
        check_source()
    elif '--test' in sys.argv:
        raise SystemExit(run_tests())
    elif '--verify-package' in sys.argv:
        index = sys.argv.index('--verify-package')
        verify_package(sys.argv[index + 1], sys.argv[index + 2])
    elif '--external' in sys.argv:
        main(initial_page='external')
    else:
        main()
