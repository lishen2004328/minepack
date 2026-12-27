"""翻译通道：OpenAI 兼容 / Anthropic / Azure 必应翻译 / 离线 mock，零第三方依赖（urllib）。

Azure Translator 就是"必应翻译"的官方服务，F0 免费层每月 200 万字符。
"""
from __future__ import annotations

import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict

SYSTEM_PROMPT = """你是 Minecraft 模组整合包的简体中文本地化译者，读者是要在游戏里做任务的玩家。

规则：
1. 只翻译，不改写内容、不补充解释、不添加注释。
2. 严格保留以下记号，位置和数量都不许变：&0-&f &k-&r 等颜色/格式码、§ 开头格式码、%s %d %1$s 等占位符、{name} 花括号占位符、\\n 换行、@p @a 等选择器、[[...]] 之类的特殊标记、URL 与文件名。
3. 模组专有名词按社区习惯译：Create=机械动力、Mekanism=通用机械、Applied Energistics=应用能源、NuclearCraft=核能工艺、Immersive Engineering=沉浸工程、PneumaticCraft=气动工艺、Draconic Evolution=龙之进化、Modern Industrialization=现代工业化、Industrial Foregoing=工业先锋、Advanced Rocketry=高级火箭、Sophisticated Storage=精致存储、Just Dire Things 保留英文、AE2 的 ME 保留英文。
4. 电压等级按 LV/MV/HV/EV/IV/SV 保留字母，可写作「低压/MV/高压/EV/IV/SV」。材料名用通行译名（Draconium=龙素、Fluix=福鲁伊克斯、Certus Quartz=赛特斯石英、Andesite=安山岩）。
5. 语气自然口语化，像中文模组汉化包，不要翻译腔；标题短小有力，正文可读性优先。
6. 输出必须是 JSON 对象：键与输入完全一致，值是字符串数组，长度与输入数组一致；不要输出任何 JSON 以外的东西。"""

USER_TEMPLATE = """把下面 JSON 里每个条目的英文翻译成简体中文，按同样结构返回。

输入（键=条目编号，值=该条目的文本分段数组）：
{payload}"""


TARGET_LANGS = {
    'zh_cn': ('简体中文', 'zh-Hans'),
    'zh_tw': ('繁體中文', 'zh-Hant'),
    'ja_jp': ('日本語', 'ja'),
    'ko_kr': ('한국어', 'ko'),
}

PROMPT_PRESETS = {
    'default': ('标准整合包', ''),
    'tech': ('科技工业风', '语气偏工程技术说明书风格，术语严谨统一（如 RF/FE 能量、自动化产线、多方块结构、压力/温度单位保留原字母）。'),
    'magic': ('魔法奇幻风', '语气偏奇幻神秘与典雅文学感，法术、仪式、维度与魔导物品译名富有史诗感与想象力，保持游戏可读性。'),
    'rpg': ('RPG 冒险风', '语气偏冒险剧情与角色扮演感，任务标题简练抓人，NPC 对白与故事描述自然生动。'),
    'concise': ('极简短文本', '尽量使用精炼短词，避免冗长修饰，适合物品名、方块名、GUI 按钮和 HUD 提示。'),
}


def target_lang_label(code: str) -> str:
    return TARGET_LANGS.get((code or 'zh_cn').lower(), TARGET_LANGS['zh_cn'])[0]


def target_lang_ms(code: str) -> str:
    return TARGET_LANGS.get((code or 'zh_cn').lower(), TARGET_LANGS['zh_cn'])[1]


def resolve_system_prompt(cfg: 'LLMConfig') -> str:
    custom = (cfg.system_prompt or '').strip()
    if custom:
        return custom
    base = SYSTEM_PROMPT.replace('简体中文', target_lang_label(cfg.target_lang))
    preset = (cfg.prompt_preset or 'default').lower()
    extra = PROMPT_PRESETS.get(preset, ('', ''))[1]
    return f'{base}\n\n风格要求：{extra}' if extra else base


class LLMError(RuntimeError):
    pass


@dataclass
class LLMConfig:
    provider: str = 'openai'          # openai | anthropic | bing | edge | mock
    base_url: str = 'https://api.openai.com/v1'
    api_key: str = ''
    model: str = 'gpt-4o-mini'
    temperature: float = 0.2
    timeout: int = 120
    retries: int = 3
    concurrency: int = 4
    batch_chars: int = 4000
    batch_items: int = 30
    max_output_tokens: int = 8000
    system_prompt: str = ''
    prompt_preset: str = 'default'    # default | tech | magic | rpg | concise
    target_lang: str = 'zh_cn'        # zh_cn | zh_tw | ja_jp | ko_kr
    region: str = ''                  # Azure 必应翻译的区域，如 eastasia / global
    proxy: str = ''                   # 可选：http://127.0.0.1:7890，给必应/Edge 通道用
    edge_ip: str = ''                 # 可选：手工固定 edge 通道的出口 IP（绕过被墙的 DNS）
    extra_headers: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> 'LLMConfig':
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def to_dict(self) -> dict:
        d = asdict(self)
        if d.get('api_key'):
            d['api_key'] = d['api_key'][:4] + '***'
        return d


def _endpoint(cfg: LLMConfig) -> str:
    base = (cfg.base_url or '').rstrip('/')
    if cfg.provider == 'anthropic':
        if base.endswith('/messages'):
            return base
        return base + '/messages'
    if base.endswith('/chat/completions'):
        return base
    return base + '/chat/completions'


def _post_json(url: str, payload, headers: dict, timeout: int, proxy: str = ''):
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(url, data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    for k, v in headers.items():
        req.add_header(k, v)
    # 显式指定 ProxyHandler：给了代理就全走它，没给就强制直连（不受环境变量影响）
    handlers = ([urllib.request.ProxyHandler({'http': proxy, 'https': proxy})] if proxy
                else [urllib.request.ProxyHandler({})])
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8', errors='replace'))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:500]
        raise LLMError(f'HTTP {exc.code}: {detail}') from exc
    except urllib.error.URLError as exc:
        raise LLMError(f'连接失败: {exc.reason}') from exc
    except TimeoutError as exc:
        raise LLMError('请求超时') from exc


# ---------------------------------------------------------------- Azure 必应翻译
BING_BASE = 'https://api.cognitive.microsofttranslator.com'
BING_CHUNK_ITEMS = 90          # 官方上限 100 条/请求，留点余量
BING_CHUNK_CHARS = 4500        # 官方上限 5 万字符/请求，机翻没必要塞满


def _bing_url(cfg: LLMConfig) -> str:
    base = (cfg.base_url or '').strip().rstrip('/')
    # 只有明确指向微软翻译的主机才采用自定义 base_url，避免配置里残留的模型端点被打到
    if 'microsofttranslator' not in base:
        base = BING_BASE
    if not base.endswith('/translate'):
        base += '/translate'
    return base + f'?api-version=3.0&from=en&to={target_lang_ms(cfg.target_lang)}'


def _bing_once(cfg: LLMConfig, texts: list[str]) -> list[str]:
    """一次请求（调用方保证不超上限）。返回与 texts 等长、同序的译文。"""
    if not cfg.api_key:
        raise LLMError('必应翻译需要 Azure 订阅密钥（api_key）')
    headers = {'Ocp-Apim-Subscription-Key': cfg.api_key}
    region = cfg.region or (cfg.extra_headers or {}).get('Ocp-Apim-Subscription-Region') or ''
    if region:
        headers['Ocp-Apim-Subscription-Region'] = region
    for k, v in (cfg.extra_headers or {}).items():
        if not str(k).startswith('Ocp-'):
            headers[k] = v
    payload = [{'Text': t if (t or '').strip() else ' '} for t in texts]
    data = _post_json(_bing_url(cfg), payload, headers, cfg.timeout)
    if not isinstance(data, list):
        raise LLMError(f'必应返回结构异常: {str(data)[:200]}')
    if len(data) != len(texts):
        raise LLMError(f'必应返回条数不符: 请求 {len(texts)} 条，返回 {len(data)} 条')
    out = []
    for d in data:
        tr = (d or {}).get('translations') or [{}]
        out.append(str((tr[0] or {}).get('text') or ''))
    return out


def translate_bing(cfg: LLMConfig, texts: list[str]) -> list[str]:
    """批量直译：按条数与字符数自动切片，结果保持与输入严格同序等长。"""
    out: list[str] = []
    i, n = 0, len(texts)
    while i < n:
        chunk: list[str] = []
        size = 0
        while i < n and len(chunk) < BING_CHUNK_ITEMS:
            t = texts[i] or ''
            if chunk and size + len(t) > BING_CHUNK_CHARS:
                break
            chunk.append(t)
            size += len(t)
            i += 1
        out.extend(_bing_once(cfg, chunk))
    return out


# ---------------------------------------------------------------- Edge 客户端翻译（免密钥）
# 微软 2026-08 下线了 edge.microsoft.com/translate/auth，改用这个无需任何鉴权的端点：
#   POST https://edge.microsoft.com/translate/translatetext?from=en&to=zh-Hans&isEnterpriseClient=false
#   Content-Type: application/json, body 是字符串数组，返回 [{"translations":[{"text":...}]}]
EDGE_TEXT_API = 'https://edge.microsoft.com/translate/translatetext'
EDGE_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
           '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0')
EDGE_CHUNK_ITEMS = 400      # 实测 500 条一批约 5 秒；放宽批次可把请求数从 137 降到 21
EDGE_CHUNK_CHARS = 18000    # 服务端上限约 5 万字符，留足余量
# 国内部分线路会把 edge.microsoft.com 的 DNS 解析结果（150.171.x.x）整段阻断，
# 但微软的边缘 IP 仍有可达的：直接连 IP + 正确的 SNI 主机名就能通。
EDGE_FALLBACK_IPS = ('13.107.42.16',)
EDGE_DNS_TIMEOUT = 8
_EDGE_DNS_DEAD = False   # 本进程内一旦发现 DNS 路由被阻断，后续直接走备用 IP


# Minecraft 颜色/格式码：&1 &o §r 之类；%s/%1$s/%,d 这类占位符；以及原文里字面的 \n（反斜杠+n）。
# 机器翻译会把 & 码吞掉或重排，所以发请求前先换成 [[n]] 占位符，翻完再换回来。
# 「Titanium Shield」级保护：FTB Quests 标签、Patchouli 宏 $(...)、物品标签 <item:...>、Markdown 链接地址。
_FTB_TAG = r'\{@[A-Za-z_]+[^{}\n]*\}|\{[A-Za-z_]+\\?:[^{}\n]*\}'
_PATCHOULI_MACRO = r'\$\([^)\n]{0,80}\)'
_ITEM_TAG = r'<(?:item|block|fluid|entity|tag):[^>\n]{1,100}>'
_MDX_TAG = r'</?[A-Za-z][A-Za-z0-9_]*(?:\s+[^>\n]*?)?/?>'
_MD_IMG = r'!\[[^\]\n]{0,80}\]\([^)\n]{1,200}\)'
_MD_URL = r'(?<=\]\()[^)\s]+'
MC_FMT_RE = re.compile(
    r'\\n'
    r'|\\[&§ ]'                       # FTB Quests 的转义写法：\& 表示字面 &，\ 表示空格
    r'|[&§][0-9a-fk-orA-FK-ORx]'
    r'|%(?:\d+\$)?[-#+0,(]*\d*(?:\.\d+)?[a-zA-Z]'
    r'|\n'
    r'|' + _PATCHOULI_MACRO +
    r'|' + _ITEM_TAG +
    r'|' + _MDX_TAG +
    r'|' + _MD_IMG +
    r'|' + _MD_URL +
    r'|' + _FTB_TAG)
_FMT_SLOT_RE = re.compile(r'\[{2,}\s*(\d+)\s*\]*|\[\s*(\d+)\s*\]{2,}')   # 兼容翻译服务增删方括号（[[[1]] / [[1] / [1]] / [[1]]]），彻底杜绝残留孤立 [ 或 ]


def _fmt_tokens(text: str) -> list[tuple[bool, str]]:
    """把文本切成 [(是否格式码, 片段), ...]。"""
    toks: list[tuple[bool, str]] = []
    pos = 0
    for m in MC_FMT_RE.finditer(text):
        if m.start() > pos:
            toks.append((False, text[pos:m.start()]))
        toks.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        toks.append((False, text[pos:]))
    return toks


def _protect_formats(texts: list[str]) -> tuple[list[str], list[list[str]]]:
    """把格式码抽成 [[n]] 占位符，返回 (保护后的文本, 每段对应的原始码表)。"""
    safe: list[str] = []
    table: list[list[str]] = []
    for t in texts:
        codes: list[str] = []

        def repl(m):
            codes.append(m.group(0))
            return f'[[{len(codes) - 1}]]'

        safe.append(MC_FMT_RE.sub(repl, t) if t else t)
        table.append(codes)
    return safe, table


def _restore_formats(text: str, codes: list[str], src: str = '') -> str:
    if not codes or not text:
        return text

    def repl(m):
        i = int(m.group(1) or m.group(2))
        return codes[i] if i < len(codes) else m.group(0)

    out = _FMT_SLOT_RE.sub(repl, text)
    # 兜底清理 Edge 偶尔在占位符紧邻处多出的孤立 [ / ] / []（仅当数量超出原文时才删，绝不误伤合法 [Click Here]）
    if not src or out.count('[') > src.count('['):
        if not src or '[]' not in src:
            out = re.sub(r'(?<=(?:/>|[&§]r))\s*\[\]', '', out)
        pat_l = re.compile(r'\[(?=(?:[&§][0-9a-fk-orA-FK-ORx]|\$\(|</|<[A-Za-z]|%(?:\d+\$)?[sd]))')
        while (not src or out.count('[') > src.count('[')):
            nxt = pat_l.sub('', out, count=1)
            if nxt == out:
                break
            out = nxt
    if not src or out.count(']') > src.count(']'):
        pat_r = re.compile(r'(?<=(?:/>|[&§][0-9a-fk-orA-FK-ORx]))\](?!\()')
        while (not src or out.count(']') > src.count(']')):
            nxt = pat_r.sub('', out, count=1)
            if nxt == out:
                break
            out = nxt
    return out


def _codes_intact(src: str, dst: str) -> bool:
    """译文的格式码多重集是否与原文一致。"""
    from collections import Counter
    return Counter(MC_FMT_RE.findall(src)) == Counter(MC_FMT_RE.findall(dst))


def _dechunk(data: bytes) -> bytes:
    """解码 HTTP/1.1 的 Transfer-Encoding: chunked。"""
    out = b''
    while data:
        line, _, data = data.partition(b'\r\n')
        try:
            n = int(line.split(b';')[0].strip() or b'0', 16)
        except ValueError:
            break
        if n == 0:
            break
        out += data[:n]
        data = data[n + 2:]
    return out


def _post_json_via_ip(host: str, ip: str, path_qs: str, payload, headers: dict, timeout: int):
    """绕过 DNS：TCP 连指定 IP，TLS 用 host 做 SNI，手写 HTTP/1.1 POST。"""
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    lines = [f'POST {path_qs} HTTP/1.1', f'Host: {host}',
             'Content-Type: application/json', f'Content-Length: {len(body)}',
             'Connection: close']
    for k, v in headers.items():
        lines.append(f'{k}: {v}')
    req = ('\r\n'.join(lines) + '\r\n\r\n').encode('utf-8') + body

    ctx = ssl.create_default_context()
    raw = socket.create_connection((ip, 443), timeout=timeout)
    try:
        s = ctx.wrap_socket(raw, server_hostname=host)
        try:
            s.sendall(req)
            buf = b''
            while True:
                piece = s.recv(65536)
                if not piece:
                    break
                buf += piece
        finally:
            try:
                s.close()
            except OSError:
                pass
    finally:
        try:
            raw.close()
        except OSError:
            pass

    head, _, rest = buf.partition(b'\r\n\r\n')
    status = head.split(b'\r\n', 1)[0].decode('latin-1') if head else '(空响应)'
    if ' 200 ' not in status:
        raise LLMError(f'HTTP {status}: {rest[:300].decode("utf-8", errors="replace")}')
    if b'transfer-encoding: chunked' in head.lower():
        rest = _dechunk(rest)
    return json.loads(rest.decode('utf-8', errors='replace'))


def _edge_url(cfg: LLMConfig) -> str:
    base = (cfg.base_url or '').strip()
    if 'translatetext' not in base:
        base = EDGE_TEXT_API
    base = base.rstrip('/')
    sep = '&' if '?' in base else '?'
    return f'{base}{sep}from=en&to={target_lang_ms(cfg.target_lang)}&isEnterpriseClient=false'


def _edge_call(cfg: LLMConfig, chunk: list[str]):
    """一次 Edge 请求：先走正常 DNS；失败则按「IP 直连 + 正确 SNI」重试。"""
    global _EDGE_DNS_DEAD
    url = _edge_url(cfg)
    headers = {'User-Agent': EDGE_UA}
    proxy = getattr(cfg, 'proxy', '') or ''
    pinned = (getattr(cfg, 'edge_ip', '') or '').strip()

    parts = urllib.parse.urlsplit(url)
    path_qs = (parts.path or '/') + (('?' + parts.query) if parts.query else '')
    host = parts.hostname or 'edge.microsoft.com'

    if pinned:
        return _post_json_via_ip(host, pinned, path_qs, chunk, headers, cfg.timeout)

    # 本进程内已确认 DNS 那条路不通，就不再每次白等超时
    if not _EDGE_DNS_DEAD:
        try:
            return _post_json(url, chunk, headers, min(cfg.timeout, EDGE_DNS_TIMEOUT), proxy)
        except LLMError as exc:
            if proxy or not EDGE_FALLBACK_IPS:
                raise
            # 服务端给了明确 HTTP 响应（4xx/5xx）说明网络是通的，换 IP 没意义
            if str(exc).startswith('HTTP '):
                raise
            _EDGE_DNS_DEAD = True

    last: Exception | None = None
    for ip in ((pinned,) if pinned else EDGE_FALLBACK_IPS):
        try:
            return _post_json_via_ip(host, ip, path_qs, chunk, headers, cfg.timeout)
        except Exception as ip_exc:
            last = ip_exc
    raise LLMError(f'Edge 通道全部出口均失败：{last}') from last


def _edge_raw(cfg: LLMConfig, chunk: list[str]) -> list[str]:
    """一次请求，返回与 chunk 等长同序的原始译文。"""
    data = _edge_call(cfg, chunk)
    if not isinstance(data, list) or len(data) != len(chunk):
        raise LLMError(f'Edge 翻译返回结构异常: {str(data)[:200]}')
    res: list[str] = []
    for d in data:
        tr = (d or {}).get('translations') or [{}]
        res.append(str((tr[0] or {}).get('text') or ''))
    return res


def _translate_split(cfg: LLMConfig, text: str) -> str:
    """长文本兜底：按格式码切碎，只翻「文字片段」，再把原码原样拼回去。

    颜色码一个字都不会丢，代价是片段之间失去上下文（只有个别长任务书会走到这里）。
    """
    toks = _fmt_tokens(text)
    idx = [i for i, (is_code, t) in enumerate(toks) if not is_code and t.strip()]
    if not idx:
        return text
    parts = [toks[i][1] for i in idx]
    got = _edge_raw(cfg, parts)
    new = list(toks)
    for i, g in zip(idx, got):
        new[i] = (False, g)
    joined = ''.join(t for _, t in new)
    return joined if _codes_intact(text, joined) else text


def translate_edge(cfg: LLMConfig, texts: list[str]) -> list[str]:
    """Edge 浏览器内置翻译通道：不要 key、支持批量，结果与输入同序等长。"""
    out: list[str] = []
    i, n = 0, len(texts)
    while i < n:
        chunk: list[str] = []
        size = 0
        while i < n and len(chunk) < EDGE_CHUNK_ITEMS:
            t = texts[i] or ''
            if chunk and size + len(t) > EDGE_CHUNK_CHARS:
                break
            chunk.append(t if t.strip() else ' ')
            size += len(t)
            i += 1
        safe, table = _protect_formats(chunk)
        got = _edge_raw(cfg, safe)
        for k, txt in enumerate(got):
            src = chunk[k]
            fixed = _restore_formats(txt, table[k] if k < len(table) else [], src=src)
            # 长文本里占位符偶发被吞/被重排，退回「按码切碎」再翻一次
            if MC_FMT_RE.search(src) and not _codes_intact(src, fixed):
                fixed = _translate_split(cfg, src)
            out.append(fixed)
    return out


def chat(cfg: LLMConfig, user_content: str) -> str:
    if cfg.provider == 'mock':
        return ''
    if cfg.provider == 'bing':
        return translate_bing(cfg, [user_content])[0]
    if cfg.provider == 'edge':
        return translate_edge(cfg, [user_content])[0]
    system = resolve_system_prompt(cfg)
    if cfg.provider == 'anthropic':
        headers = {'x-api-key': cfg.api_key, 'anthropic-version': '2023-06-01'}
        headers.update(cfg.extra_headers or {})
        payload = {
            'model': cfg.model,
            'max_tokens': cfg.max_output_tokens,
            'temperature': cfg.temperature,
            'system': system,
            'messages': [{'role': 'user', 'content': user_content}],
        }
        data = _post_json(_endpoint(cfg), payload, headers, cfg.timeout)
        blocks = data.get('content') or []
        return ''.join(b.get('text', '') for b in blocks if isinstance(b, dict))

    headers = {'Authorization': f'Bearer {cfg.api_key}'}
    headers.update(cfg.extra_headers or {})
    payload = {
        'model': cfg.model,
        'temperature': cfg.temperature,
        'max_tokens': cfg.max_output_tokens,
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': user_content},
        ],
    }
    data = _post_json(_endpoint(cfg), payload, headers, cfg.timeout)
    try:
        return data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f'返回结构异常: {json.dumps(data, ensure_ascii=False)[:400]}') from exc


def _extract_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r'^```(?:json)?\s*', '', t)
    t = re.sub(r'\s*```$', '', t)
    start = t.find('{')
    end = t.rfind('}')
    if start < 0 or end <= start:
        raise LLMError('响应里没有 JSON 对象')
    chunk = t[start:end + 1]
    try:
        return json.loads(chunk)
    except json.JSONDecodeError:
        # 常见问题：尾随逗号
        fixed = re.sub(r',\s*([}\]])', r'\1', chunk)
        return json.loads(fixed)


def _normalize(result: dict, items: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for it in items:
        iid = it['id']
        val = result.get(iid)
        if val is None:
            continue
        if isinstance(val, str):
            val = [val]
        if not isinstance(val, list):
            continue
        texts = [str(x) for x in val]
        if len(texts) != len(it['texts']):
            if len(texts) == 1 and it['texts']:
                texts = texts * len(it['texts'])
            else:
                continue
        if any(not t.strip() for t in texts):
            continue
        out[iid] = texts
    return out


def _bing_items(cfg: LLMConfig, items: list[dict]) -> dict[str, list[str]]:
    """把条目展平成一串文本丢给必应，再按原分段切回来。"""
    spans: list[tuple[str, int]] = []
    flat: list[str] = []
    for it in items:
        texts = it.get('texts') or []
        spans.append((it['id'], len(texts)))
        flat.extend(texts)
    if not flat:
        return {}
    tr = translate_bing(cfg, flat)
    if len(tr) != len(flat):
        raise LLMError(f'必应结果长度不符: {len(tr)} != {len(flat)}')
    out: dict[str, list[str]] = {}
    pos = 0
    for iid, n in spans:
        seg = tr[pos:pos + n]
        pos += n
        if n and all(s.strip() for s in seg):
            out[iid] = seg
    return out


def _edge_items(cfg: LLMConfig, items: list[dict]) -> dict[str, list[str]]:
    """Edge 通道：展平 → 批量 → 按原分段切回。"""
    spans: list[tuple[str, int]] = []
    flat: list[str] = []
    for it in items:
        texts = it.get('texts') or []
        spans.append((it['id'], len(texts)))
        flat.extend(texts)
    if not flat:
        return {}
    tr = translate_edge(cfg, flat)
    if len(tr) != len(flat):
        raise LLMError(f'Edge 结果长度不符: {len(tr)} != {len(flat)}')
    out: dict[str, list[str]] = {}
    pos = 0
    for iid, n in spans:
        seg = tr[pos:pos + n]
        pos += n
        if n and all(s.strip() for s in seg):
            out[iid] = seg
    return out


def translate_batch(cfg: LLMConfig, items: list[dict], on_error=None) -> dict[str, list[str]]:
    """一个批次；解析失败自动二分重试，最终失败返回已成功的部分。"""
    if cfg.provider == 'mock':
        return {it['id']: [f'【译】{t}' for t in it['texts']] for it in items}

    if not items:
        return {}
    payload = {it['id']: it['texts'] for it in items}
    user = USER_TEMPLATE.replace('简体中文', target_lang_label(cfg.target_lang)).format(
        payload=json.dumps(payload, ensure_ascii=False, indent=None))
    last_err: Exception | None = None
    for attempt in range(max(1, cfg.retries)):
        try:
            if cfg.provider == 'bing':
                return _bing_items(cfg, items)
            if cfg.provider == 'edge':
                return _edge_items(cfg, items)
            raw = chat(cfg, user)
            return _normalize(_extract_json(raw), items)
        except Exception as exc:      # 网络/解析都走同一套退避
            last_err = exc
            continue
    if len(items) > 1:
        mid = len(items) // 2
        left = translate_batch(cfg, items[:mid], on_error)
        right = translate_batch(cfg, items[mid:], on_error)
        left.update(right)
        return left
    if on_error:
        on_error(items[0]['id'], str(last_err))
    return {}


def make_batches(items: list[dict], batch_chars: int, batch_items: int) -> list[list[dict]]:
    batches: list[list[dict]] = []
    cur: list[dict] = []
    cur_chars = 0
    for it in items:
        size = sum(len(t) for t in it['texts'])
        if cur and (cur_chars + size > batch_chars or len(cur) >= batch_items):
            batches.append(cur)
            cur, cur_chars = [], 0
        cur.append(it)
        cur_chars += size
    if cur:
        batches.append(cur)
    return batches
