"""产物生成：资源包 zip、kubejs 注入、FTB 任务书 zh_cn（snbt 旧版 / json5 新版），以及就地安装。"""
from __future__ import annotations

import json
import re
import shutil
import time
import zipfile
from pathlib import Path

from . import adapters, qjson5, scan, snbt


MANIFEST_NAME = 'install_manifest.json'
BACKUP_DIR_NAME = 'backups'
BILINGUAL_MODES = ('off', 'auto', 'paren', 'newline', 'en_first')
_LATIN_RE = re.compile(r'[A-Za-z]')
_FMT_SPEC_RE = re.compile(r'%(?:\d+\$)?[-#+0,(]*\d*(?:\.\d+)?[a-zA-Z]|\{[A-Za-z0-9_.]{1,40}\}')
_STRUCTURAL_RE = re.compile(r'^\s*\{(?:@[A-Za-z_]+|[A-Za-z_]+\\?:[^{}\n]*)\}\s*$')
_COLOR_CODE_RE = re.compile(r'[&§][0-9a-fk-orA-FK-ORx]')


def _key_allows_newline(source: str, key: str, src_text: str = '') -> bool:
    """判断该条目的游戏内渲染器是否支持真正的 \\n 换行（避免显示 [LF] 方块）。

    - FTB Quests：只有 .quest_desc 富文本描述支持换行；章节/标题/子标题/任务名全部为单行。
    - Mod 语言文件：Minecraft 原版字体渲染器不会自动拆 \\n，仅当英文原文自带 \\n 时才允许换行，
      确保 0% 出现 [LF] 乱码方块。
    """
    k = str(key or '')
    if source == 'quests':
        return k.endswith('.quest_desc')
    if source == 'mods':
        return '\n' in (src_text or '')
    return False


def normalize_bilingual(mode: str | bool | None) -> str:
    if mode is True:
        return 'auto'
    if not mode or mode is False:
        return 'off'
    m = str(mode).strip().lower()
    return m if m in BILINGUAL_MODES else 'off'


def format_bilingual(src: str, dst: str, mode: str, gray: str = '§7', allow_newline: bool = True) -> str:
    """将译文与原文拼成中英对照格式；自动跳过占位符、结构标签与未变化词条。

    当 allow_newline=False 时（如任务章节标题、物品名、按钮标签等单行 UI），
    即使选择 newline 模式也会自动改用单行括号对照，防止游戏字体渲染出 [LF] 方块。
    """
    m = normalize_bilingual(mode)
    if m == 'off':
        return dst
    s = (src or '').strip()
    d = (dst or '').strip()
    if not s or not d:
        return dst
    if s.lower() == d.lower() or s in d:
        return dst
    if not _LATIN_RE.search(s):
        return dst
    if _STRUCTURAL_RE.match(s) or _FMT_SPEC_RE.search(s):
        return dst
    if '<' in s and '>' in s:
        return dst
    if '$(' in s:
        return dst
    s_clean = _COLOR_CODE_RE.sub('', s).strip() if gray else s
    if not s_clean:
        return dst
    if s_clean.lower() == _COLOR_CODE_RE.sub('', d).strip().lower():
        return dst
    multiline = ('\n' in s) or ('\n' in d)
    use_nl = allow_newline and not ('\n' in s_clean and not allow_newline)
    if m == 'auto':
        if use_nl and (multiline or len(s_clean) > 36):
            return f'{d}\n{gray}{s_clean}'
        return f'{d} ({s_clean})'
    if m == 'paren':
        if use_nl and multiline:
            return f'{d}\n{gray}{s_clean}'
        return f'{d} ({s_clean})'
    if m == 'newline':
        if use_nl:
            return f'{d}\n{gray}{s_clean}'
        return f'{d} {gray}({s_clean})' if gray else f'{d} ({s_clean})'
    if m == 'en_first':
        if use_nl and multiline:
            return f'{s_clean}\n{gray}{d}'
        return f'{s_clean} / {d}'
    return dst


def _pack_mcmeta(desc: str, pack_format: int) -> str:
    meta = {
        'pack': {
            'pack_format': int(pack_format),
            'supported_formats': [15, 99],
            'description': desc,
        }
    }
    return json.dumps(meta, ensure_ascii=False, indent=2)


def enable_resourcepack_in_options(root: Path, zip_name: str) -> bool:
    """在实例的 options.txt 的 resourcePacks:[...] 中追加 "file/<zip_name>"（自动留 .bak 备份）。"""
    opt = root / 'options.txt'
    if not opt.is_file():
        return False
    raw = opt.read_text(encoding='utf-8-sig', errors='replace')
    token = f'file/{zip_name}'
    lines = raw.splitlines()
    changed = False
    for idx, line in enumerate(lines):
        if not line.startswith('resourcePacks:'):
            continue
        try:
            arr = json.loads(line[len('resourcePacks:'):].strip())
        except Exception:
            continue
        if not isinstance(arr, list):
            continue
        if token in arr:
            return False
        arr.append(token)
        lines[idx] = 'resourcePacks:' + json.dumps(arr, ensure_ascii=False)
        changed = True
        break
    if not changed:
        lines.append('resourcePacks:' + json.dumps(['vanilla', token], ensure_ascii=False))
    bak = opt.with_suffix('.txt.bak')
    if not bak.exists():
        shutil.copy2(opt, bak)
    opt.write_text('\n'.join(lines) + ('\n' if raw.endswith('\n') else ''), encoding='utf-8')
    return True


def _safe_rel(target: Path, root_resolved: Path) -> str | None:
    try:
        return target.resolve().relative_to(root_resolved).as_posix()
    except Exception:
        return None


def _cleanup_empty_parents(path: Path, stop_at: Path) -> None:
    stop = stop_at.resolve()
    cur = path.parent
    while True:
        try:
            cur_r = cur.resolve()
        except Exception:
            break
        if cur_r == stop or stop not in cur_r.parents:
            break
        try:
            if cur_r.is_dir() and not any(cur_r.iterdir()):
                cur_r.rmdir()
                cur = cur.parent
            else:
                break
        except Exception:
            break


def _remove_resourcepack_from_options(root: Path, zip_name: str) -> bool:
    opt = root / 'options.txt'
    if not opt.is_file():
        return False
    raw = opt.read_text(encoding='utf-8-sig', errors='replace')
    token = f'file/{zip_name}'
    lines = raw.splitlines()
    changed = False
    for idx, line in enumerate(lines):
        if not line.startswith('resourcePacks:'):
            continue
        try:
            arr = json.loads(line[len('resourcePacks:'):].strip())
        except Exception:
            continue
        if not isinstance(arr, list) or token not in arr:
            continue
        arr = [x for x in arr if x != token]
        lines[idx] = 'resourcePacks:' + json.dumps(arr, ensure_ascii=False)
        changed = True
        break
    if changed:
        opt.write_text('\n'.join(lines) + ('\n' if raw.endswith('\n') else ''), encoding='utf-8')
    return changed


class _BackupTracker:
    """记录首次写入前的原始文件快照（overwritten）与新增文件（created），支持精准还原。"""

    def __init__(self, root: Path, out_dir: Path, pack_name: str, target_lang: str):
        self.root = root.resolve()
        self.out_dir = out_dir
        self.manifest_path = out_dir / MANIFEST_NAME
        self.backup_dir = out_dir / BACKUP_DIR_NAME
        self.pack_name = pack_name
        self.target_lang = target_lang
        self.overwritten: dict[str, str] = {}
        self.created: list[str] = []
        self._created_set: set[str] = set()
        self._load()

    def _load(self) -> None:
        if not self.manifest_path.is_file():
            return
        try:
            data = json.loads(self.manifest_path.read_text(encoding='utf-8'))
            if str(Path(data.get('root', '')).resolve()).lower() != str(self.root).lower():
                return
            self.overwritten = dict(data.get('overwritten') or {})
            for r in (data.get('created') or []):
                if r not in self._created_set and r not in self.overwritten:
                    self._created_set.add(r)
                    self.created.append(r)
        except Exception:
            pass

    def record(self, target: Path) -> None:
        rel = _safe_rel(target, self.root)
        if not rel or rel in self.overwritten or rel in self._created_set:
            return
        if target.is_file():
            bkp = self.backup_dir / rel
            bkp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, bkp)
            self.overwritten[rel] = rel
        else:
            self._created_set.add(rel)
            self.created.append(rel)

    def record_tree_existing(self, target_dir: Path) -> None:
        if not target_dir.is_dir():
            return
        for f in target_dir.rglob('*'):
            if f.is_file():
                self.record(f)

    def record_tree_created(self, target_dir: Path) -> None:
        if not target_dir.is_dir():
            return
        for f in target_dir.rglob('*'):
            if f.is_file():
                rel = _safe_rel(f, self.root)
                if rel and rel not in self.overwritten and rel not in self._created_set:
                    self._created_set.add(rel)
                    self.created.append(rel)

    def save(self) -> None:
        data = {
            'version': 1,
            'root': str(self.root),
            'pack_name': self.pack_name,
            'target_lang': self.target_lang,
            'updated_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'overwritten': self.overwritten,
            'created': self.created,
        }
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def build(scan_result: dict, translations: dict[str, list[str]], out_dir: Path,
          pack_name: str = '整合包汉化补丁', pack_format: int = 34,
          install: bool = True, write_kubejs: bool = True,
          target_lang: str = 'zh_cn', enable_options: bool = False,
          bilingual: str | bool | None = 'off',
          bilingual_scopes: list[str] | str | None = None) -> dict:
    lang = (target_lang or 'zh_cn').lower()
    bi_mode = normalize_bilingual(bilingual)
    bi_scopes = scan.normalize_scopes(bilingual_scopes) if bi_mode != 'off' else None
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    root = Path(scan_result['path'])
    if scan_result.get('single_file'):
        install = False
    tracker = _BackupTracker(root, out_dir, pack_name, lang) if install else None
    items = scan_result['items']
    report = {
        'pack_name': pack_name,
        'target_lang': lang,
        'bilingual': bi_mode,
        'bilingual_scopes': sorted(bi_scopes) if bi_scopes else (['all'] if bi_mode != 'off' else []),
        'mods': {}, 'quests': {}, 'files': [], 'warnings': [],
    }

    def _use_bi(it) -> bool:
        return bi_mode != 'off' and (bi_scopes is None or scan.item_scope(it) in bi_scopes)

    # ---------- 1. mods：按命名空间合并 ----------
    by_ns: dict[str, dict[str, str]] = {}
    mod_done = 0
    for it in items:
        if it['source'] != 'mods':
            continue
        tr = translations.get(it['id'])
        if not tr:
            continue
        val = tr[0]
        if not val.strip():
            continue
        if _use_bi(it):
            src_txt = (it.get('texts') or [''])[0]
            val = format_bilingual(
                src_txt, val, bi_mode, gray='§7',
                allow_newline=_key_allows_newline('mods', it.get('key') or '', src_txt),
            )
        by_ns.setdefault(it['ns'], {})[it['key']] = val
        mod_done += 1
    report['mods'] = {'namespaces': len(by_ns), 'keys': mod_done}

    rp_path = out_dir / f'{pack_name}.zip'
    with zipfile.ZipFile(rp_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('pack.mcmeta', _pack_mcmeta(pack_name, pack_format))
        for ns, kvs in sorted(by_ns.items()):
            zf.writestr(f'assets/{ns}/lang/{lang}.json',
                        json.dumps(kvs, ensure_ascii=False, indent=2))
    report['files'].append(str(rp_path))

    if install:
        target = root / 'resourcepacks' / rp_path.name
        tracker.record(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rp_path, target)
        report['files'].append(str(target))
        if enable_options:
            try:
                tracker.record(root / 'options.txt')
                if enable_resourcepack_in_options(root, rp_path.name):
                    report['options_enabled'] = True
            except Exception as exc:
                report['warnings'].append(f'写入 options.txt 失败：{exc}')

    # ---------- 2. kubejs 注入 ----------
    if write_kubejs and by_ns and install:
        kj = root / 'kubejs' / 'assets'
        count = 0
        for ns, kvs in by_ns.items():
            d = kj / ns / 'lang'
            d.mkdir(parents=True, exist_ok=True)
            # 与已有文件合并，避免覆盖其他来源
            existing = {}
            f = d / 'zh_cn.json'
            if f.exists():
                try:
                    existing = json.loads(f.read_text(encoding='utf-8-sig'))
                except Exception:
                    existing = {}
            tracker.record(f)
            existing.update(kvs)
            f.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding='utf-8')
            count += 1
        report['kubejs'] = {'namespaces': count}

    # ---------- 3. FTB 任务书 ----------
    quests_file = root / 'config' / 'ftbquests' / 'quests' / 'lang' / 'en_us.snbt'
    if scan_result.get('quests', {}).get('file') and quests_file.exists():
        src = quests_file.read_text(encoding='utf-8-sig', errors='replace')
        entries = snbt.parse(src)
        quest_tr: dict[str, list[str]] = {}
        for it in items:
            if it['source'] != 'quests':
                continue
            tr = translations.get(it['id'])
            if tr:
                if _use_bi(it):
                    srcs = it.get('texts') or []
                    can_nl = _key_allows_newline('quests', it.get('key') or '')
                    quest_tr[it['key']] = [
                        format_bilingual(srcs[i], tr[i], bi_mode, gray='&7', allow_newline=can_nl) if i < len(srcs) else tr[i]
                        for i in range(len(tr))
                    ]
                else:
                    quest_tr[it['key']] = tr
        new_text, done, skipped = snbt.rebuild(src, entries, quest_tr)
        dst = quests_file.with_name('zh_cn.snbt')
        out_copy = out_dir / 'zh_cn.snbt'
        if install and dst.exists():
            backup = dst.with_suffix('.snbt.bak')
            shutil.copy2(dst, backup)
            report['quests']['backup'] = str(backup)
        out_copy.write_text(new_text, encoding='utf-8')
        report['files'].append(str(out_copy))
        if install:
            tracker.record(dst)
            dst.write_text(new_text, encoding='utf-8')
            report['files'].append(str(dst))
        report['quests'].update({'replaced': done, 'skipped': skipped, 'entries': len(entries)})
    else:
        # 新版 FTB Quests：lang/en_us/*.json5 → lang/zh_cn/*.json5
        en_dir = root / 'config' / 'ftbquests' / 'quests' / 'lang' / 'en_us'
        zh_dir = en_dir.parent / 'zh_cn'
        if scan_result.get('quests', {}).get('format') == 'json5' and en_dir.is_dir():
            quest_tr: dict[str, list[str]] = {}
            for it in items:
                if it['source'] != 'quests':
                    continue
                tr = translations.get(it['id'])
                if tr:
                    if _use_bi(it):
                        srcs = it.get('texts') or []
                        can_nl = _key_allows_newline('quests', it.get('key') or '')
                        quest_tr[it['key']] = [
                            format_bilingual(srcs[i], tr[i], bi_mode, gray='&7', allow_newline=can_nl) if i < len(srcs) else tr[i]
                            for i in range(len(tr))
                        ]
                    else:
                        quest_tr[it['key']] = tr

            out_mirror = out_dir / 'quests_zh_cn'
            if out_mirror.exists():
                shutil.rmtree(out_mirror)
            stat = qjson5.write_zh_cn(en_dir, out_mirror, quest_tr)
            report['files'].append(str(out_mirror))

            if install:
                if zh_dir.exists():
                    tracker.record_tree_existing(zh_dir)
                    backup = zh_dir.with_name('zh_cn.bak')
                    if not backup.exists():
                        shutil.copytree(zh_dir, backup)
                        report['quests']['backup'] = str(backup)
                    shutil.rmtree(zh_dir)
                shutil.copytree(out_mirror, zh_dir)
                tracker.record_tree_created(zh_dir)
                report['files'].append(str(zh_dir))
            report['quests'].update({'format': 'json5', **stat})

    # ---------- 4. 扩展适配器：Patchouli 手册 & GuideME/AE2 指南 ----------
    p_rep = adapters.build_patchouli(root, translations, out_dir, install=install,
                                     on_before_write=(tracker.record if tracker else None))
    if p_rep:
        report['patchouli'] = p_rep
        report['files'].append(p_rep['out'])
    g_rep = adapters.build_guides(root, translations, out_dir, install=install, target_lang=lang,
                                  on_before_write=(tracker.record if tracker else None))
    if g_rep:
        report['guides'] = g_rep
        report['files'].append(g_rep['out'])
    jd_rep = adapters.build_jar_docs(root, translations, out_dir, install=install, target_lang=lang,
                                     on_before_write=(tracker.record if tracker else None))
    if jd_rep:
        report['jar_docs'] = jd_rep
        report['files'].append(jd_rep['out'])

    if tracker:
        tracker.save()
        report['manifest'] = str(tracker.manifest_path)

    report['finished'] = time.strftime('%Y-%m-%d %H:%M:%S')
    (out_dir / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    report['files'].append(str(out_dir / 'report.json'))
    return report


def restore(root: Path, out_dir: Path, pack_name: str = '整合包汉化补丁',
            dry_run: bool = False, keep_backups: bool = False) -> dict:
    """将整合包实例还原为 minepack 安装前的状态（绝不删除本地 SQLite 译文库）。

    - 精准模式（manifest）：按 install_manifest.json + backups/ 逐文件恢复与移除新增。
    - 兼容模式（legacy_bak）：旧版本未生成清单时，安全移除资源包 zip、回退 options.txt 与任务书 .bak。
    """
    root = Path(root).resolve()
    out_dir = Path(out_dir)
    if not root.is_dir():
        raise FileNotFoundError(f'目录不存在：{root}')

    manifest_path = out_dir / MANIFEST_NAME
    backup_dir = out_dir / BACKUP_DIR_NAME
    warnings: list[str] = []
    samples_restore: list[str] = []
    samples_delete: list[str] = []
    restored = 0
    deleted = 0
    options_updated = False

    def _add_sample(lst: list[str], rel: str):
        if len(lst) < 12:
            lst.append(rel)

    use_manifest = False
    manifest = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            if str(Path(manifest.get('root', '')).resolve()).lower() == str(root).lower():
                use_manifest = True
        except Exception as exc:
            warnings.append(f'读取还原清单失败，降级为备份兼容模式：{exc}')

    if use_manifest:
        m_pack = manifest.get('pack_name') or pack_name
        overwritten = dict(manifest.get('overwritten') or {})
        created = list(manifest.get('created') or [])

        for rel, bkp_rel in overwritten.items():
            target = (root / rel).resolve()
            src = backup_dir / bkp_rel
            if root not in target.parents:
                continue
            if not src.is_file():
                warnings.append(f'备份文件缺失，已跳过：{rel}')
                continue
            _add_sample(samples_restore, rel)
            restored += 1
            if rel == 'options.txt':
                options_updated = True
            if not dry_run:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)

        for rel in created:
            target = (root / rel).resolve()
            if root not in target.parents:
                continue
            if target.is_file():
                _add_sample(samples_delete, rel)
                deleted += 1
                if not dry_run:
                    target.unlink()
                    _cleanup_empty_parents(target, root)

        if 'options.txt' not in overwritten:
            if dry_run:
                opt = root / 'options.txt'
                if opt.is_file() and f'file/{m_pack}.zip' in opt.read_text(encoding='utf-8-sig', errors='replace'):
                    options_updated = True
            else:
                options_updated = _remove_resourcepack_from_options(root, f'{m_pack}.zip') or options_updated

        if not dry_run and not keep_backups:
            if manifest_path.is_file():
                manifest_path.unlink()
            if backup_dir.is_dir():
                shutil.rmtree(backup_dir, ignore_errors=True)

        return {
            'ok': True,
            'mode': 'manifest',
            'dry_run': dry_run,
            'root': str(root),
            'pack_name': m_pack,
            'restored': restored,
            'deleted': deleted,
            'options_updated': options_updated,
            'samples_restore': samples_restore,
            'samples_delete': samples_delete,
            'warnings': warnings,
            'can_restore': bool(restored or deleted or options_updated),
        }

    # ---------- 兼容模式：旧版本安装无 manifest ----------
    rp_name = f'{pack_name}.zip'
    rp = root / 'resourcepacks' / rp_name
    if rp.is_file():
        rel = _safe_rel(rp, root) or rp_name
        _add_sample(samples_delete, rel)
        deleted += 1
        if not dry_run:
            rp.unlink()

    opt = root / 'options.txt'
    opt_bak = root / 'options.txt.bak'
    if opt_bak.is_file():
        _add_sample(samples_restore, 'options.txt')
        restored += 1
        options_updated = True
        if not dry_run:
            shutil.copy2(opt_bak, opt)
            if not keep_backups:
                opt_bak.unlink()
    elif opt.is_file():
        if dry_run:
            if f'file/{rp_name}' in opt.read_text(encoding='utf-8-sig', errors='replace'):
                options_updated = True
        else:
            options_updated = _remove_resourcepack_from_options(root, rp_name)

    snbt_zh = root / 'config' / 'ftbquests' / 'quests' / 'lang' / 'zh_cn.snbt'
    snbt_bak = snbt_zh.with_suffix('.snbt.bak')
    if snbt_bak.is_file():
        _add_sample(samples_restore, _safe_rel(snbt_zh, root) or 'zh_cn.snbt')
        restored += 1
        if not dry_run:
            shutil.copy2(snbt_bak, snbt_zh)
            if not keep_backups:
                snbt_bak.unlink()

    q_zh_dir = root / 'config' / 'ftbquests' / 'quests' / 'lang' / 'zh_cn'
    q_bak_dir = q_zh_dir.with_name('zh_cn.bak')
    if q_bak_dir.is_dir():
        cnt = sum(1 for f in q_bak_dir.rglob('*') if f.is_file())
        if cnt:
            _add_sample(samples_restore, f'config/ftbquests/quests/lang/zh_cn/（{cnt} 个文件）')
            restored += cnt
            if not dry_run:
                if q_zh_dir.exists():
                    shutil.rmtree(q_zh_dir)
                shutil.copytree(q_bak_dir, q_zh_dir)
                if not keep_backups:
                    shutil.rmtree(q_bak_dir, ignore_errors=True)

    kj_dir = root / 'kubejs' / 'assets'
    if kj_dir.is_dir():
        warnings.append('当前实例由旧版构建，未生成精准快照清单；为防止误删整合包自带文件，kubejs/assets/ 下的文件未自动删除。使用新版重新构建一次后即可支持逐文件精准还原。')

    return {
        'ok': True,
        'mode': 'legacy_bak',
        'dry_run': dry_run,
        'root': str(root),
        'pack_name': pack_name,
        'restored': restored,
        'deleted': deleted,
        'options_updated': options_updated,
        'samples_restore': samples_restore,
        'samples_delete': samples_delete,
        'warnings': warnings,
        'can_restore': bool(restored or deleted or options_updated),
    }
