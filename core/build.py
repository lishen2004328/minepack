"""产物生成：资源包 zip、kubejs 注入、FTB 任务书 zh_cn（snbt 旧版 / json5 新版），以及就地安装。"""
from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path

from . import adapters, qjson5, snbt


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


def build(scan_result: dict, translations: dict[str, list[str]], out_dir: Path,
          pack_name: str = '整合包汉化补丁', pack_format: int = 34,
          install: bool = True, write_kubejs: bool = True,
          target_lang: str = 'zh_cn', enable_options: bool = False) -> dict:
    lang = (target_lang or 'zh_cn').lower()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    root = Path(scan_result['path'])
    if scan_result.get('single_file'):
        install = False
    items = scan_result['items']
    report = {'pack_name': pack_name, 'target_lang': lang, 'mods': {}, 'quests': {}, 'files': [], 'warnings': []}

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
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(rp_path, target)
        report['files'].append(str(target))
        if enable_options:
            try:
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
                    quest_tr[it['key']] = tr

            out_mirror = out_dir / 'quests_zh_cn'
            if out_mirror.exists():
                shutil.rmtree(out_mirror)
            stat = qjson5.write_zh_cn(en_dir, out_mirror, quest_tr)
            report['files'].append(str(out_mirror))

            if install:
                if zh_dir.exists():
                    backup = zh_dir.with_name('zh_cn.bak')
                    if not backup.exists():
                        shutil.copytree(zh_dir, backup)
                        report['quests']['backup'] = str(backup)
                    shutil.rmtree(zh_dir)
                shutil.copytree(out_mirror, zh_dir)
                report['files'].append(str(zh_dir))
            report['quests'].update({'format': 'json5', **stat})

    # ---------- 4. 扩展适配器：Patchouli 手册 & GuideME/AE2 指南 ----------
    p_rep = adapters.build_patchouli(root, translations, out_dir, install=install)
    if p_rep:
        report['patchouli'] = p_rep
        report['files'].append(p_rep['out'])
    g_rep = adapters.build_guides(root, translations, out_dir, install=install, target_lang=lang)
    if g_rep:
        report['guides'] = g_rep
        report['files'].append(g_rep['out'])

    report['finished'] = time.strftime('%Y-%m-%d %H:%M:%S')
    (out_dir / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    report['files'].append(str(out_dir / 'report.json'))
    return report
