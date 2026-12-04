#!/usr/bin/env python3
"""B2A kontrol raporu: bir sitenin yapay zekâ ajanlarına nasıl göründüğünü ölçer.

Kullanım:
  python3 b2a_kontrol.py https://marka.com            -> rapor.html
  python3 b2a_kontrol.py --dosya sayfa.html --ad "Marka"  (yerel HTML dosyası ile)
Çıktı: b2a_rapor_<alan>.html (yazdırılabilir, PDF'e çevrilebilir)
"""
import argparse, datetime, html, json, re, sys, urllib.request, urllib.parse
from html.parser import HTMLParser

UA = 'Mozilla/5.0 (compatible; SaliheAI-B2A-Check/1.0; +https://saliheai.github.io/b2a.html)'
AI_BOTS = ['GPTBot', 'OAI-SearchBot', 'ChatGPT-User', 'ClaudeBot', 'Claude-User', 'PerplexityBot', 'Google-Extended', 'Applebot-Extended', 'CCBot']


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'tr,en;q=0.8'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(4_000_000)
            enc = r.headers.get_content_charset() or 'utf-8'
            return r.status, raw.decode(enc, 'replace')
    except urllib.error.HTTPError as e:
        return e.code, ''
    except Exception:
        return None, ''


class Page(HTMLParser):
    """Collects what an agent that does not run JavaScript can see."""
    SKIP = {'script', 'style', 'noscript', 'svg', 'template'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text, self.skip, self.cur = [], 0, None
        self.title, self.meta, self.og, self.h1, self.jsonld = '', {}, {}, [], []
        self.lang, self.links, self.imgs, self.imgs_alt = '', 0, 0, 0
        self._buf, self._in_ld, self._in_title, self._in_h1 = [], False, False, False
        self.in_body = False

    def handle_starttag(self, tag, a):
        a = dict(a)
        if tag == 'html': self.lang = a.get('lang', '')
        if tag == 'body': self.in_body = True
        if tag == 'script' and (a.get('type') or '').lower() == 'application/ld+json':
            self._in_ld, self._buf = True, []
        if tag in self.SKIP: self.skip += 1
        if tag == 'title': self._in_title = True
        if tag == 'h1': self._in_h1, self._buf_h1 = True, []
        if tag == 'meta':
            n = (a.get('name') or '').lower(); p = (a.get('property') or '').lower()
            if n: self.meta[n] = a.get('content', '')
            if p.startswith('og:'): self.og[p] = a.get('content', '')
        if tag == 'a' and a.get('href'): self.links += 1
        if tag == 'img':
            self.imgs += 1
            if (a.get('alt') or '').strip(): self.imgs_alt += 1

    def handle_endtag(self, tag):
        if tag == 'script' and self._in_ld:
            self._in_ld = False; self.jsonld.append(''.join(self._buf))
        if tag in self.SKIP and self.skip: self.skip -= 1
        if tag == 'title': self._in_title = False
        if tag == 'h1' and self._in_h1:
            self._in_h1 = False; self.h1.append(' '.join(''.join(self._buf_h1).split()))

    def handle_data(self, d):
        if self._in_ld: self._buf.append(d); return
        if self._in_title: self.title += d
        if self._in_h1: self._buf_h1.append(d)
        if not self.skip and self.in_body: self.text.append(d)


def ld_types(blocks):
    types, ok, bad = [], 0, 0
    def walk(o):
        if isinstance(o, dict):
            t = o.get('@type')
            if t: types.extend(t if isinstance(t, list) else [t])
            for v in o.values(): walk(v)
        elif isinstance(o, list):
            for v in o: walk(v)
    for b in blocks:
        try: walk(json.loads(b)); ok += 1
        except Exception: bad += 1
    return types, ok, bad


def robots_ai(txt):
    """Return {bot: 'izin'|'engelli'} for AI bots based on simple robots.txt parsing."""
    groups, agents, rules = [], [], []
    for line in txt.splitlines():
        line = line.split('#')[0].strip()
        if not line or ':' not in line: continue
        k, v = [x.strip() for x in line.split(':', 1)]
        k = k.lower()
        if k == 'user-agent':
            if rules: groups.append((agents, rules)); agents, rules = [], []
            agents.append(v)
        elif k in ('allow', 'disallow'):
            rules.append((k, v))
    if agents: groups.append((agents, rules))
    def blocked(bot):
        for ags, rs in groups:
            if any(a.lower() == bot.lower() for a in ags):
                return any(k == 'disallow' and v == '/' for k, v in rs)
        for ags, rs in groups:
            if '*' in ags:
                return any(k == 'disallow' and v == '/' for k, v in rs)
        return False
    return {b: ('engelli' if blocked(b) else 'izin') for b in AI_BOTS}


def analyse(html_src, base=None):
    p = Page(); p.feed(html_src)
    text = ' '.join(' '.join(p.text).split())
    words = len(text.split())
    types, ld_ok, ld_bad = ld_types(p.jsonld)
    res = {'words': words, 'sample': text[:400], 'title': p.title.strip(), 'desc': p.meta.get('description', ''),
           'h1': p.h1, 'lang': p.lang, 'og': p.og, 'types': types, 'ld_ok': ld_ok, 'ld_bad': ld_bad,
           'imgs': p.imgs, 'imgs_alt': p.imgs_alt}
    if base:
        root = '{0.scheme}://{0.netloc}/'.format(urllib.parse.urlsplit(base))
        s, r = fetch(root + 'robots.txt'); res['robots'] = robots_ai(r) if s == 200 else None
        s, l = fetch(root + 'llms.txt'); res['llms'] = (s == 200 and len(l.strip()) > 20 and '<html' not in l[:200].lower())
        s, m = fetch(root + 'sitemap.xml'); res['sitemap'] = (s == 200 and ('<urlset' in m or '<sitemapindex' in m))
    return res


def score(r):
    """Simple 0-100 readiness score, explained in plain Turkish."""
    checks = []
    def add(q, ok, w, good, bad, fix):
        checks.append({'q': q, 'ok': ok, 'w': w, 'msg': good if ok else bad, 'fix': fix})
    n = r['words']
    add('Yapay zekâ sayfanızı okuyabiliyor mu?', n >= 300, 25,
        f'Evet. Sayfanızda {n} kelime okuyabildi.',
        f'Çok az. Sayfanızda sadece {n} kelime okuyabildi; ne sattığınızı göremiyor.',
        'Ürün adlarını, açıklamaları ve fiyatları yapay zekânın görebileceği şekilde sayfaya yazmak.')
    add('Sayfanın adı ve kısa tanımı var mı?', bool(r['title']) and bool(r['desc']), 10,
        'Evet, var.', 'Eksik.',
        'Sayfaya markanızı tek cümlede anlatan bir başlık ve kısa bir tanım eklemek.')
    has_org = any(t in r['types'] for t in ('Organization', 'Store', 'OnlineStore', 'LocalBusiness', 'ProfessionalService', 'Brand'))
    add('Yapay zekâ markanızı tanıyor mu?', has_org, 15,
        'Evet, markanızın kimlik bilgileri tanımlı.', 'Hayır, markanızın kim olduğu yapay zekâya anlatılmamış.',
        'Markanızın adını, iletişim bilgilerini ve sosyal hesaplarını yapay zekânın anlayacağı bir "kimlik kartı" olarak sayfaya eklemek.')
    has_prod = 'Product' in r['types'] and 'Offer' in r['types']
    add('Ürün, fiyat ve stok bilgisi anlaşılıyor mu?', has_prod, 20,
        'Evet, ürün bilgileri yapay zekânın anlayacağı şekilde yazılmış.', 'Hayır, yapay zekâ ürünlerinizi ve fiyatlarınızı ayırt edemiyor.',
        'Her ürüne fiyat, stok, malzeme, beden, kargo ve iade bilgisini yapay zekânın anlayacağı şekilde eklemek.')
    if r.get('llms') is not None:
        add('Yapay zekâya özel tanıtım dosyanız var mı?', bool(r['llms']), 10,
            'Evet, var.', 'Hayır, yok.',
            'Markanızı ve ürünlerinizi kısaca anlatan, yapay zekâya özel bir tanıtım dosyası hazırlamak.')
    if r.get('robots') is not None:
        blocked = [b for b, v in r['robots'].items() if v == 'engelli']
        add('Yapay zekâ asistanlarına kapınız açık mı?', not blocked, 10,
            'Evet, asistanlar sitenize girebiliyor.', f'Bazı asistanların sitenize girmesi engellenmiş ({len(blocked)} tane).',
            'Alışveriş asistanlarının sitenize girebildiğinden emin olmak.')
    if r.get('sitemap') is not None:
        add('Sayfalarınızın listesi yayında mı?', bool(r['sitemap']), 5,
            'Evet.', 'Hayır, bulunamadı.', 'Bütün ürün sayfalarınızın listesini (site haritası) yayınlamak.')
    alt_ok = r['imgs'] == 0 or r['imgs_alt'] / max(r['imgs'], 1) >= 0.8
    add('Fotoğrafların açıklaması var mı?', alt_ok, 5,
        'Evet.', f"{r['imgs']} fotoğrafın sadece {r['imgs_alt']} tanesinde açıklama var.",
        'Ürün fotoğraflarına ürünü anlatan kısa açıklamalar eklemek.')
    total = sum(c['w'] for c in checks)
    got = sum(c['w'] for c in checks if c['ok'])
    return round(100 * got / total), checks


def report(name, url, r, sc, checks):
    e = html.escape
    today = datetime.date.today().strftime('%d.%m.%Y')
    color = '#1f8a4c' if sc >= 70 else '#c98a00' if sc >= 40 else '#c0392b'
    verdict = ('Yapay zekâ sitenizi büyük ölçüde okuyabiliyor.' if sc >= 70 else
               'Yapay zekâ sitenizi kısmen okuyabiliyor, önemli eksikler var.' if sc >= 40 else
               'Yapay zekâ sitenizi neredeyse hiç okuyamıyor.')
    rows = ''.join(f"<li class='{'ok' if c['ok'] else 'no'}'><b>{e(c['q'])}</b><span>{e(c['msg'])}</span></li>" for c in checks)
    todo = sorted([c for c in checks if not c['ok']], key=lambda c: -c['w'])[:3]
    todo_html = ''.join(f"<li>{e(c['fix'])}</li>" for c in todo) or '<li>Temel her şey yerinde. Sıradaki adım: yapay zekâ asistanlarının sizi önerip önermediğini düzenli takip etmek.</li>'
    sample = r['sample'][:220] + ('…' if len(r['sample']) > 220 else '')
    return f'''<!DOCTYPE html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Yapay Zekâ Kontrol Raporu · {e(name)}</title>
<style>
@page{{size:A4;margin:12mm}}
body{{margin:0;background:#f4ede5;color:#1e1511;font:14px/1.5 Inter,system-ui,sans-serif}}
.page{{max-width:820px;margin:0 auto;padding:28px 24px}}
.top{{display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid #d8c9bb;padding-bottom:10px}}
.brand{{font-family:Georgia,serif;font-weight:700;font-size:18px}}.brand b{{color:#ff3f86}}
h1{{font-family:Georgia,serif;font-size:26px;margin:18px 0 2px}}h2{{font-family:Georgia,serif;font-size:18px;margin:18px 0 8px}}
.mut{{color:#6b5a50}}
.score{{display:flex;gap:18px;align-items:center;background:#fff;border-radius:16px;padding:16px;margin-top:14px}}
.ring{{width:84px;height:84px;border-radius:50%;display:grid;place-items:center;font:700 28px Georgia,serif;color:{color};border:8px solid {color};flex:none}}
.why{{background:#eadfd3;border-radius:12px;padding:12px 14px;margin-top:12px}}
.sample{{background:#18110e;color:#f2e8dd;border-radius:12px;padding:10px 12px;font:12px/1.45 ui-monospace,monospace;margin-top:6px}}
ul.c{{list-style:none;padding:0;margin:0;display:grid;gap:6px}}
ul.c li{{background:#fff;border-radius:10px;padding:8px 12px 8px 40px;position:relative;display:grid}}
ul.c li::before{{position:absolute;left:12px;top:8px;font-size:15px}}
ul.c li.ok::before{{content:"✅"}}ul.c li.no::before{{content:"❌"}}
ul.c span{{color:#6b5a50;font-size:13px}}
ol{{margin:0;padding-left:20px}}ol li{{margin-bottom:4px}}
.cta{{background:#ff3f86;color:#fff;border-radius:14px;padding:14px 16px;margin-top:16px}}.cta a{{color:#fff;font-weight:600}}
.note{{font-size:11px;color:#6b5a50;margin-top:10px}}
@media print{{body{{background:#fff}}.page{{padding:0}}}}
</style></head><body><div class="page">
<div class="top"><div class="brand">Salihe <b>AI</b> Studio</div><div class="mut">{today}</div></div>
<h1>Yapay Zekâ Kontrol Raporu</h1>
<p class="mut">{e(name)} · {e(url)}</p>
<div class="score"><div class="ring">{sc}</div><div><b style="font-size:16px">{verdict}</b><p class="mut" style="margin:4px 0 0">100 üzerinden puan. Puan ne kadar yüksekse, yapay zekâ asistanları sitenizi o kadar iyi anlıyor.</p></div></div>
<div class="why"><b>Bu neden önemli?</b> Müşteriler artık ürün aramak için ChatGPT gibi yapay zekâ asistanlarına soruyor: "Bana 4.000 TL altında deri bir sneaker bul." Asistan sitenizi okuyamazsa sizi öneremez.</div>
<h2>Yapay zekâ sayfanızda bunu görüyor:</h2>
<div class="sample">{e(sample) or '(hiçbir şey göremiyor)'}</div>
<h2>Kontrol ettiklerimiz</h2>
<ul class="c">{rows}</ul>
<h2>Ne yapmalı?</h2>
<ol>{todo_html}</ol>
<div class="cta"><b>Bunları sizin için yapabiliriz.</b> Sitenizin görünüşü değişmez. <a href="https://saliheai.github.io/b2a.html">saliheai.github.io/b2a</a> · WhatsApp: +90 545 714 37 28</div>
<p class="note">Bu rapor sitenizin ana sayfasının otomatik incelemesidir. Yapay zekâ asistanlarının sizi önereceğinin garantisi değildir, ama okunamayan bir site önerilemez.</p>
</div></body></html>'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('url', nargs='?')
    ap.add_argument('--dosya'); ap.add_argument('--ad'); ap.add_argument('--cikti')
    a = ap.parse_args()
    if a.dosya:
        src = open(a.dosya, encoding='utf-8').read(); url = a.url or a.dosya; base = None
    else:
        if not a.url: sys.exit('URL ya da --dosya gerekli')
        url = a.url if a.url.startswith('http') else 'https://' + a.url
        status, src = fetch(url)
        if not src: sys.exit(f'Sayfa alınamadı (durum: {status}).')
        base = url
    r = analyse(src, base)
    sc, checks = score(r)
    host = urllib.parse.urlsplit(url).netloc or 'yerel'
    name = a.ad or host
    out = a.cikti or f"b2a_rapor_{re.sub(r'[^a-z0-9]+', '_', host.lower()).strip('_')}.html"
    open(out, 'w', encoding='utf-8').write(report(name, url, r, sc, checks))
    print(f'{name}: puan {sc}/100, {r["words"]} kelime -> {out}')


if __name__ == '__main__':
    main()
