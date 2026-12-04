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
        s, m = fetch(root + 'sitemap.xml'); res['sitemap'] = (s == 200 and '<urlset' in m or '<sitemapindex' in m)
    return res


def score(r):
    """Simple 0-100 readiness score; each check is explained in the report."""
    checks = []
    def add(name, ok, weight, why, fix):
        checks.append({'name': name, 'ok': ok, 'w': weight, 'why': why, 'fix': fix})
    add('JavaScript olmadan okunan metin', r['words'] >= 300, 25,
        f"Ajan bu sayfada {r['words']} kelime okuyabiliyor.",
        'Ürün adı, açıklama, fiyat ve stok bilgisini sayfanın HTML\'ine doğrudan yerleştirmek.')
    add('Sayfa başlığı ve açıklaması', bool(r['title']) and bool(r['desc']), 10,
        f"Başlık: {r['title'] or 'yok'} · Açıklama: {'var' if r['desc'] else 'yok'}",
        'Her sayfaya özgün bir başlık ve 1-2 cümlelik açıklama yazmak.')
    has_org = any(t in r['types'] for t in ('Organization', 'Store', 'OnlineStore', 'LocalBusiness', 'ProfessionalService', 'Brand'))
    add('Marka tanımı (schema.org)', has_org, 15,
        'Markanın kim olduğu, iletişim ve sosyal hesapları makinenin okuyacağı dilde ' + ('tanımlı.' if has_org else 'tanımlı değil.'),
        'Organization / OnlineStore yapılandırılmış verisi eklemek.')
    has_prod = 'Product' in r['types'] and 'Offer' in r['types']
    add('Ürün ve fiyat verisi (schema.org)', has_prod, 20,
        'Ürün, fiyat ve stok bilgisi yapılandırılmış veri olarak ' + ('var.' if has_prod else 'bulunamadı.'),
        'Ürün sayfalarına Product + Offer verisi eklemek: fiyat, para birimi, stok, malzeme, beden, kargo, iade.')
    if r.get('llms') is not None:
        add('llms.txt', bool(r['llms']), 10, 'Yapay zekâ ajanları için özet dosyası ' + ('var.' if r['llms'] else 'yok.'),
            'Markayı, ürün kategorilerini, kargo ve iade koşullarını anlatan bir llms.txt hazırlamak.')
    if r.get('robots') is not None:
        blocked = [b for b, v in r['robots'].items() if v == 'engelli']
        add('Yapay zekâ botlarına erişim', not blocked, 10,
            'Engellenen yapay zekâ botları: ' + (', '.join(blocked) if blocked else 'yok.'),
            'robots.txt dosyasında alışveriş asistanlarının botlarına izin verip vermeyeceğinize bilinçli karar vermek.')
    if r.get('sitemap') is not None:
        add('Site haritası', bool(r['sitemap']), 5, 'sitemap.xml ' + ('bulundu.' if r['sitemap'] else 'bulunamadı.'),
            'Tüm ürün sayfalarını içeren güncel bir sitemap.xml yayınlamak.')
    alt_ok = r['imgs'] == 0 or r['imgs_alt'] / max(r['imgs'], 1) >= 0.8
    add('Görsel açıklamaları', alt_ok, 5, f"{r['imgs']} görselin {r['imgs_alt']} tanesinde açıklama (alt) var.",
        'Ürün görsellerine ürünü anlatan kısa açıklamalar eklemek.')
    total = sum(c['w'] for c in checks)
    got = sum(c['w'] for c in checks if c['ok'])
    return round(100 * got / total), checks


def report(name, url, r, sc, checks):
    e = html.escape
    today = datetime.date.today().strftime('%d.%m.%Y')
    color = '#1f8a4c' if sc >= 70 else '#c98a00' if sc >= 40 else '#c0392b'
    level = 'İyi durumda' if sc >= 70 else 'Geliştirilmeli' if sc >= 40 else 'Ajanlar sitenizi büyük ölçüde okuyamıyor'
    rows = ''.join(
        f"<tr><td>{'✅' if c['ok'] else '❌'}</td><td><b>{e(c['name'])}</b><br><span>{e(c['why'])}</span></td>"
        f"<td>{'' if c['ok'] else e(c['fix'])}</td></tr>" for c in checks)
    todo = [c for c in checks if not c['ok']]
    todo.sort(key=lambda c: -c['w'])
    todo_html = ''.join(f"<li><b>{e(c['name'])}:</b> {e(c['fix'])}</li>" for c in todo[:3]) or '<li>Temel kontrollerin hepsi geçti. Sıradaki adım, asistanlara ürün kategorinizi sorarak önerileri takip etmek.</li>'
    bots = ''
    if r.get('robots'):
        bots = '<h2>Yapay zekâ botlarının erişimi</h2><p class="mut">robots.txt dosyanıza göre:</p><div class="bots">' + ''.join(
            f"<span class='{'b-ok' if v == 'izin' else 'b-no'}'>{e(b)}: {v}</span>" for b, v in r['robots'].items()) + '</div>'
    return f'''<!DOCTYPE html><html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>B2A Kontrol Raporu · {e(name)}</title>
<style>
body{{margin:0;background:#f4ede5;color:#1e1511;font:15px/1.55 Inter,system-ui,sans-serif}}
.page{{max-width:860px;margin:0 auto;padding:40px 28px}}
.top{{display:flex;justify-content:space-between;align-items:baseline;border-bottom:1px solid #d8c9bb;padding-bottom:14px}}
.brand{{font-family:Georgia,serif;font-weight:700;font-size:20px}}.brand b{{color:#ff3f86}}
h1{{font-family:Georgia,serif;font-size:32px;margin:28px 0 4px}}h2{{font-family:Georgia,serif;font-size:22px;margin:30px 0 10px}}
.mut{{color:#6b5a50}}
.score{{display:flex;gap:24px;align-items:center;background:#fff;border-radius:18px;padding:22px;margin-top:20px}}
.ring{{width:120px;height:120px;border-radius:50%;display:grid;place-items:center;font:700 34px Georgia,serif;color:{color};border:10px solid {color};flex:none}}
.kpis{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:16px}}
.kpi{{background:#fff;border-radius:14px;padding:14px}}.kpi strong{{display:block;font:700 26px Georgia,serif;color:#ff3f86}}
table{{width:100%;border-collapse:collapse;background:#fff;border-radius:14px;overflow:hidden}}
td{{padding:12px;border-bottom:1px solid #eadfd3;vertical-align:top}}td:first-child{{width:28px}}td span{{color:#6b5a50;font-size:13px}}td:last-child{{width:42%;font-size:13px}}
.sample{{background:#18110e;color:#f2e8dd;border-radius:14px;padding:16px;font:13px/1.5 ui-monospace,monospace;white-space:pre-wrap}}
.bots{{display:flex;flex-wrap:wrap;gap:8px}}.bots span{{padding:4px 10px;border-radius:999px;font-size:13px}}
.b-ok{{background:#dff3e6}}.b-no{{background:#fbe0dc}}
ol li{{margin-bottom:8px}}
.cta{{background:#ff3f86;color:#fff;border-radius:18px;padding:22px;margin-top:30px}}.cta a{{color:#fff;font-weight:600}}
.note{{font-size:12px;color:#6b5a50;margin-top:24px}}
@media print{{body{{background:#fff}}.page{{padding:0}}}}
@media(max-width:600px){{.kpis{{grid-template-columns:1fr}}.score{{flex-direction:column;align-items:flex-start}}}}
</style></head><body><div class="page">
<div class="top"><div class="brand">Salihe <b>AI</b> Studio</div><div class="mut">{today}</div></div>
<h1>B2A Kontrol Raporu</h1>
<p class="mut">{e(name)} · {e(url)}</p>
<div class="score"><div class="ring">{sc}</div><div><b style="font-size:18px">{level}</b><p class="mut">Bu puan, sitenizin bir yapay zekâ alışveriş asistanı tarafından ne kadar okunup anlaşılabildiğini gösterir. Asistanların sizi önereceğinin garantisi değildir, ama okunamayan bir site önerilemez.</p></div></div>
<div class="kpis">
<div class="kpi"><strong>{r['words']}</strong>JavaScript olmadan okunabilen kelime</div>
<div class="kpi"><strong>{len(set(r['types']))}</strong>yapılandırılmış veri türü</div>
<div class="kpi"><strong>{'Var' if r.get('llms') else 'Yok'}</strong>llms.txt</div>
</div>
<h2>Bir yapay zekâ ajanı sayfanızda ne görüyor?</h2>
<p class="mut">JavaScript çalıştırmayan bir ajanın sayfanızın başında okuduğu metin:</p>
<div class="sample">{e(r['sample']) or '(okunabilir metin bulunamadı)'}</div>
<h2>Kontroller</h2>
<table>{rows}</table>
{bots}
<h2>Öncelikli 3 adım</h2>
<ol>{todo_html}</ol>
<div class="cta"><b>Bu adımları sizin için uygulayabiliriz.</b><br>Mevcut sitenizin görünüşü değişmeden, sayfalarınızı yapay zekâ ajanlarının okuyabileceği hale getiriyoruz ve önerileri düzenli olarak takip ediyoruz.<br><a href="https://saliheai.github.io/b2a.html">saliheai.github.io/b2a</a> · WhatsApp: +90 545 714 37 28 · hello.saliheai@gmail.com</div>
<p class="note">Bu rapor tek bir sayfanın otomatik incelemesine dayanır. Ürün sayfaları ayrıca incelendiğinde sonuçlar değişebilir.</p>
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
