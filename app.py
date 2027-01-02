"""SN Voice LR - bolkar Transport LR (Bilty) bharein.
Mic -> Whisper (Hindi) -> Claude (fields) -> editable form -> SQLite -> PDF."""
import io, json, re, sqlite3, difflib, functools, datetime as dt
import pandas as pd
import re
import streamlit as st
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

st.set_page_config(page_title="National Freight Carriers - Voice LR", page_icon="🚚", layout="centered")
try:
    S = dict(st.secrets)
except Exception:
    S = {}
COMPANY = S.get("COMPANY_NAME", "National Freight Carriers")
ADDRESS = S.get("COMPANY_ADDRESS", "")
PREFIX = S.get("LR_PREFIX", "LR")
import os
SB_TABLE = str(S.get("SUPABASE_TABLE", "lr_nationalfreight")).strip() or "lr_nationalfreight"   # Supabase mein is customer ki apni table
ALL_COPIES = ["CONSIGNEE COPY", "CONSIGNOR COPY", "DRIVER COPY", "TRANSPORTER COPY"]   # LR PDF mein ye 4 page
PW_ROW = "__APP_PASSWORD__"   # Supabase mein password ka hash isi naam ki row mein (LR list mein nahi dikhti)
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lr.db")

# ---------- database ----------
def db():
    c = sqlite3.connect(DB)
    c.execute("create table if not exists parties(name text primary key)")
    c.execute("create table if not exists settings(k text primary key, v text)")
    c.execute("""create table if not exists lr(id integer primary key autoincrement,
        lr_no text, date text, consignor text, consignee text, frm text, to_ text,
        truck text, packages text, packing text, descr text, weight text, cweight text,
        ftype text, freight text, advance text, created text)""")
    have = [r[1] for r in c.execute("pragma table_info(lr)")]
    for col in ("rate", "stch", "gench", "value", "invoice", "items", "data", "updated"):
        if col not in have:
            c.execute(f"alter table lr add column {col} text")
    return c

def parties():
    with db() as c:
        return [r[0] for r in c.execute("select name from parties order by name")]

# National Freight Carriers ki details - unke chhape hue LR + bill se.
# Company Details tab se badal sakte hain (GSTIN / email / bank khaali karke Save karein to LR-bill par nahi chhapenge).
DEF = {"COMPANY_NAME": "National Freight Carriers", "TAGLINE": "(FLEET OWNERS, TRANSPORT CONTRACTORS)", "TOP_LINE": "JAI MATA DI",
       "COMPANY_ADDRESS": "Opp. R.K. Structure, Sondongri, Ring Road No. 2, RAIPUR (C.G.) 492099",
       "GSTIN": "22AWSPM9123G1ZC", "PAN": "AWSPM9123G", "EMAIL": "mishrap.2011@rediffmail.com",
       "BILL_EMAIL": "mishrasp.2011@rediffmail.com",
       "MOBILES": "94060-28778", "JURISDICTION": "Raipur",
       "BANK_NAME": "IDBI BANK", "BANK_BRANCH": "Tatibandh Branch", "BANK_AC": "1103102000002202", "BANK_IFSC": "IBKL0001103",
       "LR_PREFIX": "", "LR_START": "1", "WA_TO": "919406028778", "BILL_PREFIX": "", "BILL_START": "1", "PAPER_TINT": "0"}

CAN_BLANK = {"GSTIN", "PAN", "EMAIL", "BILL_EMAIL", "MOBILES", "TAGLINE", "TOP_LINE", "JURISDICTION", "BANK_NAME", "BANK_BRANCH", "BANK_AC", "BANK_IFSC", "WA_TO"}

def cfg(key, default=""):
    """Pehle app ki Company Details (database), phir secrets.toml, phir National Freight Carriers ki default details."""
    with db() as c:
        r = c.execute("select v from settings where k=?", (key,)).fetchone()
    if r and r[0] == "" and key in CAN_BLANK:   # user ne jaan-boojh kar khaali kiya - default wapas mat laao
        return ""
    return r[0] if r and r[0] not in (None, "") else str(S.get(key, DEF.get(key, default)) or default)

# ---------- LR storage (laptop: SQLite file | online: Supabase, taaki restart par LR na mitein) ----------
def _sb():
    u, k = str(S.get("SUPABASE_URL", "")).strip().rstrip("/"), str(S.get("SUPABASE_KEY", "")).strip()
    if not (u and k):
        return None
    h = {"apikey": k, "Content-Type": "application/json"}
    if not k.startswith("sb_"):   # purani (JWT) keys ko Authorization bhi chahiye; naye sb_secret_/sb_publishable_ keys ko nahi
        h["Authorization"] = "Bearer " + k
    return u, h

def storage_mode():
    return "Supabase (online, surakshit)" if _sb() else "Is computer ki file (lr.db)"

def _chk(r):
    if r.status_code >= 400:
        raise RuntimeError(f"Supabase {r.status_code}: {r.text[:300]}")

def lr_pack(d):
    o = {k: d.get(k, "") for k in KEYS + ["cweight", "date", "ftype", "wunit", "cunit", "consignor_gst", "consignee_gst", "gst_payer", "insured", "runit"]}
    o["copies"] = d.get("copies") or list(ALL_COPIES)
    o["sign"] = bool(d.get("sign", True)); o["items"] = d.get("items") or []
    if d.get("bill"):
        o["bill"] = d["bill"]
    if d.get("no_lr"):       # bina LR ka bill (sirf invoice)
        o["no_lr"] = True
    return o

def _from_row(r):
    if r.get("data"):
        d = json.loads(r["data"])
    else:   # purane LR (jo naye format se pehle save hue)
        d = {k: r.get(k) or "" for k in KEYS + ["date", "ftype"]}
        d["frm"], d["to"] = r.get("frm") or "", r.get("to_") or ""
        d["items"] = json.loads(r["items"]) if r.get("items") else [{"packages": r.get("packages") or "", "packing": r.get("packing") or "", "descr": r.get("descr") or ""}]
        d["sign"] = True
    d.setdefault("wunit", "KG"); d.setdefault("cunit", "KG")
    d.setdefault("gst_payer", "Consignor"); d.setdefault("insured", ""); d.setdefault("copies", list(ALL_COPIES))
    if d["copies"] == ["CONSIGNEE COPY"]:   # pehle wale LR (tab default 1 copy thi) - ab chaaron copy
        d["copies"] = list(ALL_COPIES)
    for k in KEYS + ["date", "ftype"]:
        d.setdefault(k, "")
    d["packages"], d["packing"], d["descr"] = items_summary(d["items"])
    d["_updated"] = r.get("updated") or r.get("created") or ""
    return d

@st.cache_resource(show_spinner=False)
def _lr_cache():
    return {}

def _sb_rows(sb):
    """Supabase se SAARI rows. Supabase ek baar mein max 1000 row deta hai, isliye tukdon mein laate hain.
    Pehle chhota sa check (kitni row + aakhri save); kuch badla na ho to pichhli list hi use hoti hai."""
    import requests
    url = sb[0] + "/rest/v1/" + SB_TABLE
    h = dict(sb[1]); h["Prefer"] = "count=exact"
    r = requests.get(url + "?select=updated&order=updated.desc&limit=1", headers=h, timeout=20)
    _chk(r)
    total = int(r.headers["Content-Range"].split("/")[-1])
    top = r.json()
    last = str(top[0].get("updated") or "") if top else ""
    cache, key = _lr_cache(), (url, total, last)
    if cache.get("key") == key:
        return cache["rows"]
    rows, seen, off = [], set(), 0
    while True:
        r = requests.get(url + f"?select=lr_no,data,updated&order=updated.desc,lr_no.asc&limit=1000&offset={off}", headers=sb[1], timeout=30)
        _chk(r)
        part = r.json()
        for x in part:
            if x["lr_no"] not in seen:
                seen.add(x["lr_no"]); rows.append(x)
        off += len(part)
        if not part or off >= total:
            break
    try:   # abhi-abhi save hua ho to yaad mat rakho (usi second mein doosra save chhoot sakta hai)
        old = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last.replace("Z", "+00:00"))).total_seconds() > 5
    except (ValueError, TypeError):
        old = False
    if old:
        cache.update(key=key, rows=rows)
    return rows

def _lr_all_raw():
    """Saare saved LR, sabse naya pehle."""
    sb = _sb()
    if sb:
        return [_from_row({"data": x["data"], "updated": x.get("updated")}) for x in _sb_rows(sb) if not str(x.get("lr_no", "")).startswith("__")]
    with db() as c:
        c.row_factory = sqlite3.Row
        rows = [dict(x) for x in c.execute("select * from lr order by coalesce(updated, created) desc, id desc")]
    return [_from_row(x) for x in rows]

NOLR_PRE = "BINA-LR-"   # bina LR wale bill ki andar ki entry (LR list / register mein nahi dikhti)

def is_nolr(x):
    return bool((x or {}).get("no_lr")) or str((x or {}).get("lr_no", "")).startswith(NOLR_PRE)

def lr_show(no):
    """Bill / PDF par LR number; bina LR wale bill mein khaali."""
    return "" if str(no or "").startswith(NOLR_PRE) else str(no or "")

def lr_all(with_nolr=False):
    """Saare saved LR, sabse naya pehle. with_nolr=True: bina LR wale bill bhi."""
    out = _lr_all_raw()
    return out if with_nolr else [x for x in out if not is_nolr(x)]

def _norm_no(no):
    return str(no or "").strip().upper()

def lr_exists(no):
    n = _norm_no(no)
    return bool(n) and any(_norm_no(x["lr_no"]) == n for x in lr_all(True))

@st.cache_data(ttl=60, show_spinner=False)
def lr_numbers():
    """Live duplicate warning ke liye saved LR numbers (1 min cache, save par turant refresh)."""
    try:
        return {_norm_no(x["lr_no"]) for x in lr_all()}
    except Exception:
        return set()

def lr_get(no):
    """Ek saved LR (ya None)."""
    n = _norm_no(no)
    try:
        return next((x for x in lr_all(True) if _norm_no(x["lr_no"]) == n), None)
    except Exception:
        return None

def lr_save(d):
    """Naya LR jodta hai ya wahi LR number ho to usi ko update karta hai."""
    try:
        _lr_parties.clear(); place_names.clear()
    except Exception:
        pass
    if "bill" not in d:   # LR edit karne par uska bana hua bill na mite
        old = lr_get(d.get("lr_no"))
        if old and old.get("bill"):
            d = dict(d); d["bill"] = old["bill"]
    data = json.dumps(lr_pack(d), ensure_ascii=False)
    now = dt.datetime.now().isoformat(timespec="seconds")
    with db() as c:
        for p in (d["consignor"], d["consignee"]):
            c.execute("insert or ignore into parties values(?)", (p,))
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + "/rest/v1/" + SB_TABLE + "?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": d["lr_no"], "data": data, "updated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"})
        _chk(r)
        lr_numbers.clear()
        remember_gst(d)
        return
    cols = ["lr_no", "date", "consignor", "consignee", "frm", "to_", "truck", "packages", "packing", "descr",
            "weight", "cweight", "ftype", "freight", "advance", "value", "invoice"]
    vals = [wtxt(d, "weight") if c_ == "weight" else wtxt(d, "cweight") if c_ == "cweight" else d.get("to" if c_ == "to_" else c_, "") for c_ in cols]
    vals += [json.dumps(d.get("items") or [], ensure_ascii=False), data, now]
    with db() as c:
        row = c.execute("select id from lr where lr_no=?", (d["lr_no"],)).fetchone()
        if row:
            c.execute("update lr set " + ",".join(f"{x}=?" for x in cols + ["items", "data", "updated"]) + " where id=?", vals + [row[0]])
        else:
            c.execute(f"insert into lr({','.join(cols)},items,data,updated,created) values({','.join('?' * (len(cols) + 4))})", vals + [now])
    lr_numbers.clear()
    remember_gst(d)

def next_lr_no():
    pre = cfg("LR_PREFIX", "")
    try:
        start = int(cfg("LR_START", "1") or 1)
    except ValueError:
        start = 1
    try:
        nums = [int(m.group(1)) for x in lr_all() if x["lr_no"].upper().startswith(pre.upper()) and (m := re.search(r"(\d+)$", x["lr_no"]))]
    except Exception:
        nums = []
    return f"{pre}{max(nums + [start - 1]) + 1}"

def match_party(name):
    if not name:
        return name
    try:
        p = list(parties()) + party_names()
    except Exception:
        p = []
    low = {x.lower(): x for x in p}
    m = difflib.get_close_matches(name.lower(), list(low), n=1, cutoff=0.75)
    return low[m[0]] if m else name

# ---------- voice + AI ----------
# Model band ho jaaye (404) to agle model par apne aap chala jaata hai
GEM_MODELS = [m for m in [S.get("GEMINI_MODEL"), "gemini-3.5-flash-lite", "gemini-flash-latest"] if m]

@st.cache_resource
def _gem():
    # client ko cache mein sambhal ke rakhte hain, warna request ke beech band ho jaata hai
    from google import genai
    return genai.Client(api_key=S["GEMINI_API_KEY"])

def _gen(**kw):
    last = None
    for m in GEM_MODELS:
        try:
            return _gem().models.generate_content(model=m, **kw)
        except Exception as e:
            last = e
            if "404" in str(e) or "NOT_FOUND" in str(e):
                continue
            raise
    raise last

def hindi_mode():
    return str(st.session_state.get("f_lang", "")).startswith("हि")

def transcribe(audio_bytes, mime="audio/wav", name="voice.wav"):
    if S.get("GEMINI_API_KEY"):
        from google.genai import types
        script = ("Write names and places in Hindi Devanagari script" if hindi_mode() else "Write names in English letters")
        r = _gen(contents=[
            "Transcribe this Hindi/Hinglish/Marathi transport LR dictation exactly. "
            + script + ", numbers as digits. Return only the text.",
            types.Part.from_bytes(data=audio_bytes, mime_type=mime)])
        return r.text.strip()
    from openai import OpenAI
    cl = OpenAI(api_key=S["OPENAI_API_KEY"])
    r = cl.audio.transcriptions.create(
        model="whisper-1", file=(name, audio_bytes), language="hi",
        prompt="Transport LR bilty: from, to, consignor, consignee, packages, bags, "
               "weight kg, freight, rate, st charges, gen charges, TBB, To Pay, Paid, truck number, driver, mobile, e-way bill, advance")
    return r.text

PROMPT = """Extract transport LR (consignment note) fields from the spoken text (Hindi/Hinglish/Marathi/English).
Return ONLY a JSON object with these keys; use "" if not said, never guess:
lr_no (consignment note / LR / bilty number), date (YYYY-MM-DD or ""), consignor (name only), cnor_addr (consignor city/address if said), consignee (name only), cnee_addr (consignee city/address if said), frm, to, truck (lorry/truck number, uppercase, no spaces, e.g. CG04AB1234),
driver_name (name of the lorry driver), driver_mobile (mobile number of the lorry driver, digits only), ewaybill (E-Way Bill number, digits as said),
items (LIST, one entry per different goods/item mentioned; each entry is an object with: packages (number), packing (e.g. wooden box, bori, drum), descr (goods name); example: "2 wooden box copper rod aur 5 bori chawal" gives two entries), weight (actual weight, number exactly as said, do NOT convert), wunit (unit of actual weight: "KG", "MT" (ton/tonne/metric ton) or "Fixed" if the weight is said to be fixed; "" if not said), cweight (charged weight, number exactly as said), cunit (unit of charged weight: "KG", "MT" or "Fixed"; "" if not said),
ftype (one of TBB, To Pay, Paid, or ""), rate (freight rate per MT exactly as said, e.g. "1200" or "Fixed"), freight (freight amount, rupees number), stch (statistical / st. charges, rupees number), gench (general / gen. charges, rupees number), advance (rupees number),
gst_payer (who pays the service tax / GST: "Consignor" or "Consignee"; "" if not said), insured ("Insured" if the consignment is said to be insured, "Not Insured" if said not insured, else ""), ins_company (insurance company), ins_policy (policy number), ins_date (policy date as said), ins_risk (risk as said),
value (declared value of goods as said, text, e.g. "As per bill" or an amount), invoice (INVOICE NUMBER(S) / bill number as text, exactly as said, e.g. INV-2456; several invoices separated by comma).
Charged weight is not needed: put the weight in weight and leave cweight empty. If a weight has no unit said, leave its unit "". Write names in English letters. Text: """
PROMPT_HI = PROMPT.replace("Write names in English letters. Text: ",
    "Write consignor, consignee, cnor_addr, cnee_addr, frm, to, driver_name, descr, packing and value in HINDI DEVANAGARI script "
    "(transliterate English or Hinglish words, e.g. Raipur -> रायपुर, Shree Balaji Steel -> श्री बालाजी स्टील, bori -> बोरी). "
    "Keep truck, lr_no, invoice, ewaybill, driver_mobile, rate, all numbers and the values of ftype, wunit, cunit, gst_payer, insured in English letters/digits. Text: ")

def extract(text):
    if S.get("GEMINI_API_KEY"):
        from google.genai import types
        r = _gen(contents=(PROMPT_HI if hindi_mode() else PROMPT) + text,
            config=types.GenerateContentConfig(response_mime_type="application/json"))
        raw = r.text
    else:
        import anthropic
        cl = anthropic.Anthropic(api_key=S["ANTHROPIC_API_KEY"])
        m = cl.messages.create(model=S.get("CLAUDE_MODEL", "claude-haiku-5-5"), max_tokens=500,
                               messages=[{"role": "user", "content": (PROMPT_HI if hindi_mode() else PROMPT) + text}])
        raw = m.content[0].text
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    return json.loads(raw)

# ---------- Party GST (ek baar daala to yaad rehta hai) ----------
GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")

def _pkey(name):
    return re.sub(r"\s+", " ", str(name or "")).strip().upper()

def _pnorm(name):
    """Naam milane ke liye: M/s, . , - ( ) hatao, bade akshar, ek space. 'm/s. Tirupati Steel Ent.' -> 'TIRUPATI STEEL ENT'"""
    n = str(name or "").upper()
    n = re.sub(r"^\s*(M\s*/\s*S\.?|MESSRS\.?|SHRI|SRI)\s+", "", n)
    n = re.sub(r"[^\w\u0900-\u097F]+", " ", n)
    return re.sub(r"\s+", " ", n).strip()

def party_find(name, p=None):
    """Saved party dhoondho: pehle poora naam, phir adhoora (akela milne par), phir lagbhag milta-julta. Mile to (key, record)."""
    n = _pnorm(name)
    if not n:
        return None, {}
    try:
        p = bill_parties() if p is None else p
    except Exception:
        return None, {}
    norm = {}
    for k, v in p.items():
        norm.setdefault(_pnorm(v.get("name") or k), (k, v))
    if n in norm:
        return norm[n]
    if len(n) >= 4:
        pref = [x for x in norm if x.startswith(n + " ")]
        if len(pref) == 1:
            return norm[pref[0]]
    m = difflib.get_close_matches(n, list(norm), n=1, cutoff=0.88)
    return norm[m[0]] if m else (None, {})

def party_names():
    try:
        return sorted({str(v.get("name") or k).strip() for k, v in bill_parties().items() if str(v.get("name") or k).strip()}, key=str.upper)
    except Exception:
        return []

def gst_master():
    """{PARTY NAAM: GSTIN} - bill wali party list se."""
    try:
        return {k: v.get("gstin", "") for k, v in bill_parties().items() if v.get("gstin")}
    except Exception:
        return {}

def remember_gst(d):
    """LR save hone par Consignor/Consignee ka GSTIN party list mein yaad rakho (address/GST type wahi rehte hain)."""
    try:
        p = _party_store(); changed = False
        for who in ("consignor", "consignee"):
            nm, g = str(d.get(who, "") or "").strip(), str(d.get(who + "_gst", "") or "").strip().upper()
            ad = str(d.get("cnor_addr" if who == "consignor" else "cnee_addr", "") or "").strip()
            if not nm or not (g or ad):
                continue
            key = next((k for k, v in p.items() if _pnorm(v.get("name") or k) == _pnorm(nm)), _pkey(nm))
            rec = p.get(key, {"name": nm, "addr": "", "tax": ""})
            if g and rec.get("gstin") != g:   # naya / badla hua GSTIN yaad rakho
                rec["gstin"] = g
                code = state_of(g)[0]
                if code in GST_STATES:
                    rec["state"] = code
                p[key] = rec; changed = True
            if ad and rec.get("addr") != ad:  # naya / badla hua address yaad rakho
                rec["addr"] = ad; p[key] = rec; changed = True
        if changed:
            kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False))
    except Exception:
        pass   # GST yaad na rahe to bhi LR save ho jaana chahiye

def _party_gst_cb(who):
    """Consignor/Consignee ka naam likha -> saved party mile to uska poora naam, GSTIN aur city/address apne aap bhar do."""
    ss = st.session_state
    k = "f_cnor_gst" if who == "consignor" else "f_cnee_gst"
    ak = "f_cnor_addr" if who == "consignor" else "f_cnee_addr"
    _, rec = party_find(ss.get("f_" + who))
    for fk, val in ((k, str(rec.get("gstin", "") or "").strip().upper()), (ak, str(rec.get("addr", "") or "").strip())):
        cur = str(ss.get(fk, "") or "").strip()
        auto = ss.get("_auto_" + fk, "")
        if val:
            if not cur or cur == auto or cur.upper() == str(auto).upper():
                ss[fk] = val; ss["_auto_" + fk] = val
        elif cur and cur == auto:       # pichhli party ka apne aap bhara hua tha - hatao; haath se likha rehne do
            ss[fk] = ""; ss["_auto_" + fk] = ""
    if rec.get("name") and str(rec["name"]).strip() != str(ss.get("f_" + who) or "").strip():
        ss["f_" + who] = rec["name"]     # adhoora / alag likha naam -> saved poora naam

def _pick_party_cb(who):
    """'Saved party' list se chuna -> naam, GSTIN, address bhar do."""
    ss = st.session_state
    nm = ss.get("pick_" + who)
    if nm and nm != "—":
        ss["f_" + who] = nm
        for fk in (("f_cnor_gst", "f_cnor_addr") if who == "consignor" else ("f_cnee_gst", "f_cnee_addr")):
            ss[fk] = ""; ss["_auto_" + fk] = ""
        _party_gst_cb(who)
    ss["pick_" + who] = "—"

def _gst_upper_cb(k):
    st.session_state[k] = re.sub(r"\s+", "", str(st.session_state.get(k, ""))).upper()

# ---------- form state ----------
MAXI = 8   # ek LR mein max item lines
KEYS = ["lr_no", "consignor", "cnor_addr", "consignee", "cnee_addr", "frm", "to", "truck", "driver_name", "driver_mobile",
        "ewaybill", "weight", "rate", "freight", "stch", "gench", "advance", "value", "invoice",
        "ins_company", "ins_policy", "ins_date", "ins_risk"]
CORE_KEYS = ["consignor", "consignee", "frm", "to", "truck", "driver_name", "driver_mobile", "weight", "freight"]   # inke khaali hone par yaad dilao
GST_PAYERS = ["Consignor", "Consignee"]
INS_OPTS = ["", "Not Insured", "Insured"]
COPY_LIST = ["CONSIGNEE COPY", "CONSIGNOR COPY", "DRIVER COPY", "TRANSPORTER COPY"]
RATE_UNITS = {"MT": "Per MT", "KG": "Per KG", "FIXED": "Fixed"}

def rate_amount(qty, rate, unit):
    """Weight x Rate (MT/KG badal kar). Fixed ho to rate hi amount. Na bane to None."""
    r = num(rate)
    if not r:
        return None
    unit = str(unit or "").upper()
    if unit == "FIXED":
        return round(r, 2)
    m = re.match(r"\s*([\d,]*\.?\d+)\s*([A-Za-z]*)", str(qty or ""))
    if not m:
        return None
    q = float(m.group(1).replace(",", "")); qu = m.group(2).upper() or "KG"
    if qu == "MT" and unit == "KG":
        q *= 1000
    elif qu == "KG" and unit == "MT":
        q /= 1000
    return round(q * r, 2)

def rate_txt(d):
    """LR/bill par rate: '2500/MT', '2.50/KG', 'Fixed'. Purane LR ka likha hua rate waisa hi."""
    r = str(d.get("rate", "") or "").strip()
    u = str(d.get("runit") or "").upper()
    if not u:
        return r
    if u == "FIXED":
        return "Fixed"
    if not r:
        return ""
    return (f"{num(r):g}" if re.fullmatch(r"[\d,]*\.?\d+", r) else r) + "/" + u

def split_rate(txt):
    """Bola/likha rate '1200 per MT', '2.5/kg', 'fixed' -> (number text, unit ya '')."""
    t = str(txt or "").strip()
    u = "FIXED" if re.search(r"fix", t, re.I) else "KG" if re.search(r"\bkg|kilo", t, re.I) else "MT" if re.search(r"\bmt\b|ton", t, re.I) else ""
    m = re.search(r"[\d,]*\.?\d+", t)
    return (m.group(0).replace(",", "") if m else ("" if u == "FIXED" else t)), u

def _lr_rate_cb():
    """Rate / unit / weight badla to Freight = Weight x Rate."""
    ss = st.session_state
    r, u = split_rate(ss.get("f_rate"))
    if u:   # '1200/MT' likha to box mein sirf 1200, unit list mein
        ss["f_runit"] = u; ss["f_rate"] = r
    w, wu = parse_wt(ss.get("f_weight", ""))
    a = rate_amount(f"{w} {wu}" if w else "", ss.get("f_rate"), ss.get("f_runit"))
    if a is not None:
        ss["f_freight"] = f"{a:.2f}".rstrip("0").rstrip(".")

# ---------- LR copies: 1 ya 4 (choice yaad rehti hai - laptop aur online dono) ----------
COPY_KEY = "__LR_COPY_MODE__"
def lr_copy_mode():
    try:
        ss = st.session_state
        if "lr_ncopy" not in ss:
            ss["lr_ncopy"] = "1" if str(kv_get(COPY_KEY) or "") == "1" else "all"
        return ss["lr_ncopy"]
    except Exception:
        return "all"

def lr_copy_list():
    return ["CONSIGNEE COPY"] if lr_copy_mode() == "1" else list(ALL_COPIES)

def _ncopy_cb(wkey):
    v = st.session_state.get(wkey, "all")
    st.session_state["lr_ncopy"] = v
    try:
        kv_set(COPY_KEY, v)
    except Exception:
        pass

def copy_choice(wkey):
    """LR PDF ki copies (Naya LR, Saved LR - ek hi choice, yaad rehti hai)."""
    st.session_state[wkey] = lr_copy_mode()
    st.radio("LR PDF mein kitni copies?", ["1", "all"], key=wkey, horizontal=True, on_change=_ncopy_cb, args=(wkey,),
             format_func=lambda v: "1 copy (Consignee)" if v == "1" else "4 copies (Consignee, Consignor, Driver, Transporter)")

@st.cache_data(ttl=120, show_spinner=False)
def place_names():
    """From / To dropdown: purani LR ki jagah ke naam."""
    seen = {}
    try:
        for x in lr_all():
            for n in (x.get("frm"), x.get("to")):
                n = re.sub(r"\s+", " ", str(n or "")).strip()
                if n and _pkey(n) not in seen:
                    seen[_pkey(n)] = n
    except Exception:
        pass
    return sorted(seen.values(), key=str.upper)
def init():
    for k in KEYS:
        st.session_state.setdefault("f_" + k, "")
    st.session_state.setdefault("n_items", 1)
    for i in range(MAXI):
        for p in ("ipk", "ipack", "idesc"):
            st.session_state.setdefault(f"f_{p}_{i}", "")
    st.session_state.setdefault("f_ftype", "TBB")
    st.session_state.setdefault("f_gst_payer", "Consignor")
    st.session_state.setdefault("f_insured", "")
    st.session_state.setdefault("f_copies", list(ALL_COPIES))
    st.session_state.setdefault("f_runit", "MT")
    st.session_state.setdefault("f_date", dt.date.today())
    st.session_state.setdefault("f_cnor_gst", ""); st.session_state.setdefault("f_cnee_gst", "")
    if not st.session_state["f_lr_no"]:
        st.session_state["f_lr_no"] = next_lr_no()

LABEL = {"lr_no": "LR No.", "consignor": "Consignor", "cnor_addr": "Consignor address", "consignee": "Consignee",
         "cnee_addr": "Consignee address", "frm": "From", "to": "To",
         "truck": "Truck No.", "driver_name": "Driver ka naam", "driver_mobile": "Driver Mobile", "ewaybill": "E-Way Bill No.",
         "rate": "Rate Per MT", "stch": "St. Charges", "gench": "Gen. Charges",
         "weight": "Weight Actual", "cweight": "Weight Charged", "freight": "Freight Rs.", "advance": "Advance",
         "value": "Value", "invoice": "Invoice No.", "ins_company": "Insurance Company", "ins_policy": "Policy No.",
         "ins_date": "Policy Date", "ins_risk": "Risk"}

def apply(d):
    """Sirf wahi fields bharta hai jo bole gaye; baaki jaise hain waise rehte hain."""
    filled = []
    for k in KEYS:
        v = str(d.get(k, "") or "").strip()
        if k in ("consignor", "consignee"):
            v = match_party(v)
        if v:
            st.session_state["f_" + k] = v
            filled.append(LABEL[k])
    items = d.get("items")
    if not isinstance(items, list):
        items = []
    if not items and any(d.get(x) for x in ("packages", "packing", "descr")):
        items = [{"packages": d.get("packages", ""), "packing": d.get("packing", ""), "descr": d.get("descr", "")}]
    items = [it for it in items if isinstance(it, dict) and any(str(it.get(x, "") or "").strip() for x in ("packages", "packing", "descr"))][:MAXI]
    if items:
        st.session_state["n_items"] = len(items)
        for i in range(MAXI):
            it = items[i] if i < len(items) else {}
            st.session_state[f"f_ipk_{i}"] = str(it.get("packages", "") or "").strip()
            st.session_state[f"f_ipack_{i}"] = str(it.get("packing", "") or "").strip()
            st.session_state[f"f_idesc_{i}"] = str(it.get("descr", "") or "").strip()
        filled.append(f"Items ({len(items)})")
    w = str(d.get("weight", "") or "").strip() or str(d.get("cweight", "") or "").strip()
    u = str(d.get("wunit", "") or "").strip() or str(d.get("cunit", "") or "").strip()
    if w or u:
        st.session_state["f_weight"] = parse_wt(f"{w} {u}")[0]
        if "Weight Actual" not in filled:
            filled.append("Weight Actual")
    if d.get("ftype") in ("TBB", "To Pay", "Paid"):
        st.session_state["f_ftype"] = d["ftype"]
        filled.append("Freight type")
    gp = str(d.get("gst_payer", "") or "").strip().capitalize()
    if gp in GST_PAYERS:
        st.session_state["f_gst_payer"] = gp
        filled.append("Tax kaun dega")
    ins = str(d.get("insured", "") or "").strip().lower()
    if ins in ("insured", "not insured"):
        st.session_state["f_insured"] = "Insured" if ins == "insured" else "Not Insured"
        filled.append("Insurance")
    ss_ = st.session_state
    if str(ss_.get("f_rate", "")).strip():   # bola hua rate: '1200 per MT' -> 1200 + Per MT, freight na bola ho to Weight x Rate
        _r, _u = split_rate(ss_["f_rate"])
        if _u:
            ss_["f_runit"] = _u; ss_["f_rate"] = _r
        elif str(ss_.get("f_weight", "")).strip().lower().startswith("fix"):
            ss_["f_runit"] = "FIXED"
        if not num(ss_.get("f_freight")):
            _w, _wu = parse_wt(ss_.get("f_weight", ""))
            _a = rate_amount(f"{_w} {_wu}" if _w else "", ss_.get("f_rate"), ss_.get("f_runit"))
            if _a is not None:
                ss_["f_freight"] = f"{_a:.2f}".rstrip("0").rstrip(".")
    try:
        if d.get("date"):
            st.session_state["f_date"] = dt.date.fromisoformat(d["date"])
    except ValueError:
        pass
    for who in ("consignor", "consignee"):
        if str(d.get(who, "") or "").strip():
            _party_gst_cb(who)
    return filled

def num(x):
    try:
        return float(str(x).replace(",", "") or 0)
    except ValueError:
        return 0.0

def get_items(ss):
    out = []
    for i in range(int(ss.get("n_items", 1))):
        it = {"packages": str(ss.get(f"f_ipk_{i}", "")).strip(), "packing": str(ss.get(f"f_ipack_{i}", "")).strip(),
              "descr": str(ss.get(f"f_idesc_{i}", "")).strip()}
        if any(it.values()):
            out.append(it)
    return out

def parse_wt(text):
    """Actual Wt box ka text ('2 MT', '500 kg', '2.5 ton', 'Fixed', '5 MT fixed') ->
    (chhapne wala text, unit 'KG'/'MT'/'Fixed'). Unit na likha ho to KG."""
    t = str(text or "").strip()
    if not t:
        return "", "KG"
    low = t.lower()
    m = re.search(r"\d[\d,]*(?:\.\d+)?", t)
    n = m.group(0).replace(",", "") if m else ""
    fixed = "fix" in low
    low = re.sub(r"fix(ed)?", " ", low)   # '3mtfixed' jaisa likha ho to bhi MT pakde
    # number se chipka unit bhi chalega: 3MT, 3mt, 2.5ton, 500kg
    if re.search(r"(?<![a-z])(mt|m\.\s*t\.?|tons?|tonnes?|tn)(?![a-z])|टन", low):
        base = "MT"
    elif re.search(r"(kg|kgs|kilo|किलो)", low):
        base = "KG"
    else:
        base = "KG" if n else ""
    if fixed:
        return (f"{n} {base} FIXED".replace("  ", " ") if n else "FIXED"), "Fixed"
    return (f"{n} {base}" if n else t), (base or "KG")

def wtxt(d, which="weight"):
    """Chhapa jaane wala text. Actual: '2 MT', '500 KG', 'Fixed'. Charged: sirf unit - 'MT', 'KG' ya 'FIXED'."""
    wunit = d.get("wunit") or "KG"
    v = str(d.get("weight", "") or "").strip()
    if which == "weight":
        if wunit == "Fixed" and not v:
            return "FIXED"
        if v and not re.search(r"[A-Za-z\u0900-\u097F]", v):   # purane LR: sirf number + alag unit
            return f"{v} {wunit}"
        return v
    unit = d.get("cunit") or wunit
    if not v and unit != "Fixed":
        return ""
    return {"Fixed": "FIXED"}.get(unit, unit)

def items_summary(items):
    """DB / list / WhatsApp ke liye chhota saar."""
    pk = [it["packages"] for it in items if it["packages"]]
    try:
        total = f"{sum(float(x) for x in pk):g}" if pk else ""
    except ValueError:
        total = " + ".join(pk)
    packing = ", ".join(dict.fromkeys(it["packing"] for it in items if it["packing"]))
    descr = "; ".join(it["descr"] for it in items if it["descr"])
    return total, packing, descr

# ---------- QR code ----------
def lr_qr_text(d):
    """QR mein LR ki zaroori details (scan karne par text dikhta hai)."""
    try:
        dd = dt.date.fromisoformat(d["date"]).strftime("%d-%m-%Y")
    except ValueError:
        dd = d["date"]
    goods = "; ".join(" ".join(x for x in (it["packages"], it["packing"], it["descr"]) if x) for it in (d.get("items") or []))
    rows = [("LR No", d["lr_no"]), ("Date", dd), ("From", d["frm"]), ("To", d["to"]), ("Consignor", d["consignor"]),
            ("Consignee", d["consignee"]), ("Truck", d["truck"]), ("Goods", goods[:70]),
            ("Driver", " ".join(x for x in (d.get("driver_name", ""), d.get("driver_mobile", "")) if x)),
            ("Wt", wtxt(d)), ("Freight", (d["ftype"] + " " + d["freight"]).strip()), ("E-Way", d.get("ewaybill", "")),
            ("Inv", d.get("invoice", "")[:40])]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)

import re, base64, hmac, hashlib, zlib

_F = ["lr_no", "date", "frm", "to", "consignor", "consignee", "truck", "weight", "cweight", "ftype",
      "freight", "advance", "rate", "stch", "gench", "value", "invoice",
      "driver_name", "driver_mobile", "ewaybill", "gst_payer", "cnor_addr", "cnee_addr",
      "insured", "ins_company", "ins_policy", "ins_date", "ins_risk", "runit"]

def _qr_secret():
    return str(S.get("QR_SECRET") or "sn-voice-lr").encode()

def _clean(x):
    return str(x or "").replace("\x1f", " ").replace("\x1e", " ").replace("\x1d", " ")

def lr_token(d, descr_max=None):
    """LR ki saari details ek chhote, signed token mein (database ke bina link se LR wapas ban jaata hai)."""
    items = d.get("items") or []
    rows = []
    for it in items:
        ds = _clean(it["descr"])
        rows.append("\x1f".join([_clean(it["packages"]), _clean(it["packing"]), ds[:descr_max] if descr_max else ds]))
    head = "\x1f".join(_clean(d.get(k, "")) for k in _F) + "\x1f" + ("1" if d.get("sign", True) else "0") + "\x1f" + _clean(d.get("wunit") or "KG") + "\x1f" + _clean(d.get("cunit") or "KG")
    head += "\x1f" + _clean(d.get("consignor_gst", "")) + "\x1f" + _clean(d.get("consignee_gst", ""))   # purane QR mein ye nahi the - koi dikkat nahi
    raw = (head + "\x1d" + "\x1e".join(rows)).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    comp = co.compress(raw) + co.flush()
    sig = hmac.new(_qr_secret(), comp, hashlib.sha256).digest()[:6]
    return base64.urlsafe_b64encode(sig + comp).decode().rstrip("=")

def lr_from_token(tok):
    b = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    sig, comp = b[:6], b[6:]
    if not hmac.compare_digest(sig, hmac.new(_qr_secret(), comp, hashlib.sha256).digest()[:6]):
        raise ValueError("signature galat")
    do = zlib.decompressobj(-15)
    raw = do.decompress(comp, 20000).decode("utf-8")
    head, _, rest = raw.partition("\x1d")
    p = head.split("\x1f")
    d = {k: p[i] if i < len(p) else "" for i, k in enumerate(_F)}
    d["sign"] = (p[len(_F)] != "0") if len(p) > len(_F) else True
    d["wunit"] = p[len(_F) + 1] if len(p) > len(_F) + 1 and p[len(_F) + 1] else "KG"
    d["cunit"] = p[len(_F) + 2] if len(p) > len(_F) + 2 and p[len(_F) + 2] else "KG"
    d["consignor_gst"] = p[len(_F) + 3] if len(p) > len(_F) + 3 else ""
    d["consignee_gst"] = p[len(_F) + 4] if len(p) > len(_F) + 4 else ""
    d["gst_payer"] = d.get("gst_payer") or "Consignor"; d["copies"] = list(ALL_COPIES)
    items = []
    for r in rest.split("\x1e") if rest else []:
        q = (r.split("\x1f") + ["", "", ""])[:3]
        items.append({"packages": q[0], "packing": q[1], "descr": q[2]})
    d["items"] = items
    d["packages"], d["packing"], d["descr"] = items_summary(items)
    return d

def lr_qr_payload(d):
    """APP_URL ho to QR mein LR kholne ka link, warna LR ki details ka text."""
    base = str(cfg("APP_URL")).strip().rstrip("/")
    if base:
        if not base.startswith("http"):
            base = "https://" + base
        url = base + "/?lr=" + lr_token(d)
        if len(url) > 520:
            url = base + "/?lr=" + lr_token(d, descr_max=40)
        return url
    return lr_qr_text(d)

def pdf_name(d):
    """PDF ki file ka naam = Consignor + LR number + date (search karna aasaan)."""
    import unicodedata
    def clean(x, n):
        t = "".join(ch if (unicodedata.category(ch)[0] in "LMN" or ch in " .-_") else " " for ch in str(x or ""))
        return re.sub(r"\s+", " ", t).strip(" .")[:n]
    try:
        ds = dt.date.fromisoformat(str(d.get("date"))).strftime("%d-%m-%Y")
    except Exception:
        ds = ""
    return " ".join(x for x in (clean(d.get("consignor"), 50), clean(d.get("lr_no"), 20), ds) if x) + ".pdf"

def _auto_dl(data, fname, mime="application/pdf"):
    """Save ke baad PDF apne aap download (browser mein)."""
    import streamlit.components.v1 as components, time as _t
    b64 = base64.b64encode(data).decode()
    components.html(f"""<!-- {_t.time()} --><script>
(function(){{ const s = atob("{b64}"); const a = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) a[i] = s.charCodeAt(i);
let W = window; try {{ if (window.parent && window.parent.document) W = window.parent; }} catch (e) {{}}
const l = W.document.createElement("a"); l.href = W.URL.createObjectURL(new W.Blob([a], {{type: "{mime}"}})); l.download = {json.dumps(fname)};
l.style.display = "none"; W.document.body.appendChild(l); l.click(); setTimeout(() => l.remove(), 2000); }})();
</script>""", height=0)

def _defer_cb(key):
    """Button ka kaam agle run mein (taaza details ke saath) - taaki aakhri bhara box bhi save/PDF mein aaye."""
    st.session_state["_defer"] = key

def _run_defer(key, cb, args=(), dl=None):
    ss = st.session_state
    if dl is not None and ss.get("_autodl") == key:
        ss.pop("_autodl", None)
        _auto_dl(dl[0], dl[1])
        st.download_button("⬇️ PDF download na hui ho to yahan dabayein", dl[0], file_name=dl[1], mime="application/pdf",
                           use_container_width=True, key="again_" + key)
    if ss.get("_defer") != key:
        return
    ss.pop("_defer", None)
    for m in ("msg2", "bmsg"):
        ss.pop(m, None)
    _before = {k: ss[k] for k in list(ss.keys()) if str(k).startswith(("msg", "bmsg"))}
    g = globals()
    _ob = g.get("open_bill_cb")
    if _ob:   # bill page kholna agle run ki shuruaat mein (menu ban chuka hai)
        g["open_bill_cb"] = lambda no, *a, **k: ss.__setitem__("_open_bill_next", no)
    try:
        r = cb(*args)
    finally:
        if _ob:
            g["open_bill_cb"] = _ob
    ok = r is True or (r is None and any(str(k).startswith(("msg", "bmsg")) and isinstance(v, (tuple, list)) and v and v[0] == "success"
                                         and _before.get(k) is not v for k, v in ss.items()))
    if dl is not None and ok:
        ss["_autodl"] = key
    st.rerun()

def print_button(pdf_bytes, label="🖨️ Print", key="p", auto=False):
    """Button dabate hi browser ka Print dialog khulta hai (PDF chhupi frame mein load hoti hai).
    Mobile par PDF naye tab mein khulti hai, wahan se Share > Print karein."""
    import streamlit.components.v1 as components
    b64 = base64.b64encode(pdf_bytes).decode()
    components.html(f"""
<style>
 body{{margin:0;font-family:"Source Sans Pro",sans-serif}}
 button{{width:100%;height:40px;border-radius:8px;border:1px solid rgba(49,51,63,.25);background:#fff;
   font-size:15px;cursor:pointer;color:#31333F}}
 button:hover{{border-color:#ff4b4b;color:#ff4b4b}}
</style>
<button id="b">{label}</button>
<script>
const b64 = "{b64}";
function blobUrl(){{
  const bin = atob(b64); const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return URL.createObjectURL(new Blob([arr], {{type: "application/pdf"}}));
}}
document.getElementById("b").onclick = function(){{
  const url = blobUrl();
  if (/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) {{ window.open(url, "_blank"); return; }}
  let f = document.getElementById("pf");
  if (f) f.remove();
  f = document.createElement("iframe");
  f.id = "pf"; f.style.position = "fixed"; f.style.width = "1px"; f.style.height = "1px";
  f.style.border = "0"; f.style.opacity = "0"; f.src = url;
  f.onload = function(){{
    setTimeout(function(){{
      try {{ f.contentWindow.focus(); f.contentWindow.print(); }}
      catch (e) {{ window.open(url, "_blank"); }}
    }}, 300);
  }};
  document.body.appendChild(f);
}};
if ({'true' if auto else 'false'} && !/Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent)) {{
  setTimeout(function(){{ document.getElementById("b").click(); }}, 400);   // save ke turant baad print dialog
}}
</script>""", height=44)

def pdf_to_png(pdf_bytes):
    try:
        try:
            import pymupdf as fz
        except ImportError:
            import fitz as fz
        doc = fz.open(stream=pdf_bytes, filetype="pdf")
        return doc[0].get_pixmap(dpi=140).tobytes("png")
    except Exception:
        return None

def _qr(text):
    """QR banata hai reportlab ke apne encoder se (koi extra library nahi chahiye)."""
    from reportlab.graphics.barcode import qrencoder
    q = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.L)
    q.addData(text)
    q.make()
    return q

def qr_matrix(text):
    q = _qr(text)
    n = q.getModuleCount()
    return [[bool(q.isDark(r, c)) for c in range(n)] for r in range(n)]

def qr_png(text, box=12, border=4):
    from PIL import Image
    m = qr_matrix(text)
    n = len(m)
    im = Image.new("1", ((n + 2 * border) * box,) * 2, 1)
    px = im.load()
    for r, row in enumerate(m):
        for c, v in enumerate(row):
            if v:
                for y in range((r + border) * box, (r + border + 1) * box):
                    for x in range((c + border) * box, (c + border + 1) * box):
                        px[x, y] = 0
    buf = io.BytesIO()
    im.convert("L").save(buf, "PNG")
    return buf.getvalue()

# ---------- PDF (white LR, original format) ----------
# Code string mein hai taaki Streamlit ka 'magic' har draw call ka None screen par na chhape.

# ---------- Hindi (Devanagari) PDF mein ----------
# Reportlab Hindi ke aadhe akshar/matra theek nahi jodta, isliye Hindi wala text Pillow (raqm) se
# sahi shape karke chhoti tasveer banakar PDF mein lagaya jaata hai. English text pehle jaisa hi.
DEVA = re.compile("[ऀ-ॿ]")
_FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
_HS = 8   # 1 pt = 8 pixel (saaf print ke liye)

@functools.lru_cache(maxsize=64)
def _hfont(bold, px):
    from PIL import ImageFont
    path = os.path.join(_FONT_DIR, "Hind-Bold.ttf" if bold else "Hind-Regular.ttf")
    try:
        return ImageFont.truetype(path, px, layout_engine=ImageFont.Layout.RAQM)
    except Exception:
        return ImageFont.truetype(path, px)

def has_hindi(s):
    return bool(DEVA.search(str(s or "")))

def hwidth(s, f, sz):
    """Text ki chaudai (points) - Hindi ho to Hind font se, warna reportlab se."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    s = str(s or "")
    if has_hindi(s):
        return _hfont("Bold" in f, int(sz * _HS)).getlength(s) / _HS
    return stringWidth(s, f, sz)

def hsplit(s, f, sz, w):
    """Shabd tod kar lines banao (Hindi + English dono ke liye)."""
    lines, cur = [], ""
    for word in str(s or "").split(" "):
        t = (cur + " " + word).strip()
        if cur and hwidth(t, f, sz) > w:
            lines.append(cur); cur = word
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines

def hdraw(c, x, y, s, f, sz, rgb, al="l"):
    """Hindi text ko sahi jod-tod ke saath (x, y baseline) par chhapo."""
    from PIL import Image, ImageDraw
    from reportlab.lib.utils import ImageReader
    fnt = _hfont("Bold" in f, int(sz * _HS))
    w = fnt.getlength(s); asc, desc = fnt.getmetrics()
    im = Image.new("RGBA", (int(w) + 4, asc + desc), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((0, 0), s, font=fnt, fill=tuple(int(v * 255) for v in rgb) + (255,))
    wp = w / _HS
    x0 = x - (wp / 2 if al == "c" else wp if al == "r" else 0)
    c.drawImage(ImageReader(im), x0, y - desc / _HS, im.width / _HS, im.height / _HS, mask="auto")

_PDF_SRC = r'''
from reportlab.lib.utils import simpleSplit, ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.png")
LOGO_BILL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo_bill.png")   # bill par neela logo
SIGN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "signature.png")
SEAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seal.png")   # mohar + sign (agar upload ki ho)
has_sign = lambda: os.path.exists(SEAL) or os.path.exists(SIGN)
# National Freight Carriers ka LR (Consignment Note): A4 landscape. Design grid 1600 x 1200 (LR ki photo jaisa), page par fit.
PW, PH = 842.0, 595.0
KX, KY = PW / 1600.0, PH / 1200.0
K = KX
HEAD = (0.79, 0.34, 0.06)          # company naam - orange (LR jaisa)
HOUT = (0.45, 0.12, 0.02)          # naam ki outline
RED = (0.80, 0.08, 0.10)           # LR number, copy ka naam
LINE = (0.16, 0.16, 0.22)          # lines + labels (chhapa hua kaala)
INK = (0.03, 0.12, 0.50)           # bhari hui details (neeli syahi jaisi)
NAVY = LINE
PINK = (1.0, 0.86, 0.91); PINKL = (1.0, 0.94, 0.96)
COPY_OPTS = ["CONSIGNEE COPY", "CONSIGNOR COPY", "DRIVER COPY", "TRANSPORTER COPY"]

def _rs_ps(x):
    """Amount ko Rs aur P mein baanto: 12500.5 -> ('12,500', '50'). Khaali/0 -> ('', '')."""
    v = num(x)
    if not v:
        return "", ""
    rs, ps = inr(v).split(".")
    return rs, ps

def lr_total(d):
    """Freight + St. Charges + Gen. Charges (Advance ghatane se pehle)."""
    return sum(num(d.get(k)) for k in ("freight", "stch", "gench"))

def tint_on():
    return str(cfg("PAPER_TINT", "0")).strip().lower() in ("1", "true", "yes", "on")

def make_pdf(d):
    COMPANY = cfg("COMPANY_NAME")
    ADDRESS = cfg("COMPANY_ADDRESS")
    MOBILES = [m.strip() for m in cfg("MOBILES").split(",") if m.strip()]
    TAGLINE = cfg("TAGLINE"); TOPL = cfg("TOP_LINE"); EMAIL = cfg("EMAIL")
    JURIS = cfg("JURISDICTION")
    PAN, GST = cfg("PAN"), cfg("GSTIN")
    BANK, BRANCH, ACNO, IFSC = cfg("BANK_NAME"), cfg("BANK_BRANCH"), cfg("BANK_AC"), cfg("BANK_IFSC")
    copies = lr_copy_list()   # 1 ya 4 copy - user ki choice
    tint = tint_on()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PW, PH))
    c.setTitle(f"LR {d.get('lr_no', '')}")
    X = lambda x: x * KX
    Y = lambda y: PH - y * KY
    def T(x, y, s, sz=8, f="Helvetica", rgb=INK, al="l", maxw=None):
        s = str(s or "")
        if not s:
            return
        while maxw and hwidth(s, f, sz) > maxw * KX and sz > 4:
            sz -= 0.5
        if has_hindi(s):
            hdraw(c, X(x), Y(y), s, f, sz, rgb, al); return
        c.setFillColorRGB(*rgb); c.setFont(f, sz)
        _ = {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](X(x), Y(y), s)
    def L(x1, y1, x2, y2, w=0.8, dash=None, rgb=LINE):
        c.setStrokeColorRGB(*rgb); c.setLineWidth(w)
        _ = c.setDash(*dash) if dash else c.setDash()
        c.line(X(x1), Y(y1), X(x2), Y(y2)); c.setDash()
    def R(x1, y1, x2, y2, w=0.8, rgb=LINE, fill=None, rad=0):
        c.setStrokeColorRGB(*rgb); c.setLineWidth(w)
        if fill:
            c.setFillColorRGB(*fill)
        if rad:
            c.roundRect(X(x1), Y(y2), (x2 - x1) * KX, (y2 - y1) * KY, rad, stroke=1, fill=1 if fill else 0)
        else:
            c.rect(X(x1), Y(y2), (x2 - x1) * KX, (y2 - y1) * KY, stroke=1, fill=1 if fill else 0)
    def dots(x1, x2, y):
        L(x1, y, x2, y, 0.6, [0.6, 2.2], (0.30, 0.30, 0.36))
    def W(s, f, sz):
        return hwidth(s, f, sz) / KX
    def field(lab, x, y, x2, val, vsz=12.5, lsz=10.5):
        """'Label ........ value' (dotted line par)."""
        T(x, y, lab, lsz, "Helvetica", LINE)
        x1 = x + W(lab, "Helvetica", lsz) + 6
        dots(x1, x2, y + 4)
        T(x1 + 6, y - 3, str(val or "").strip(), vsz, "Helvetica-Bold", INK, maxw=x2 - x1 - 8)
        return x1
    def circle_word(cx_, cy_, w_, h_=30):
        c.setStrokeColorRGB(*INK); c.setLineWidth(1.3)
        c.ellipse(X(cx_ - w_ / 2 - 3), Y(cy_ + h_ / 2), X(cx_ + w_ / 2 + 3), Y(cy_ - h_ / 2), stroke=1, fill=0)

    try:
        dd = dt.date.fromisoformat(d["date"]).strftime("%d-%m-%Y")
    except ValueError:
        dd = d["date"]
    items = d.get("items")
    if items is None:
        items = [{"packages": d.get("packages", ""), "packing": d.get("packing", ""), "descr": d.get("descr", "")}]
    adv = num(d.get("advance")); total = lr_total(d)
    payer = d.get("gst_payer") or "Consignor"
    ins = d.get("insured") or ""

    for copy_title in copies:
        c.setFillColorRGB(*(PINK if tint else (1, 1, 1))); c.rect(0, 0, PW, PH, fill=1, stroke=0)
        R(22, 14, 1578, 1186, 1.6, rad=5)
        # ---------------- header ----------------
        yh = 46
        if GST:
            T(48, yh, "GSTIN : " + GST, 10.5, "Helvetica-Bold", LINE); yh += 30
        if PAN:
            T(48, yh, "PAN : " + PAN, 11, "Helvetica-Bold", LINE)
        if TOPL:
            T(800, 46, TOPL.upper(), 11.5, "Helvetica-Bold", LINE, "c")
        if JURIS:
            jt = f"Subject to {JURIS} Jurisdiction"
            T(800, 76, jt, 10, "Helvetica", LINE, "c")
            jw = W(jt, "Helvetica", 10); L(800 - jw / 2, 80, 800 + jw / 2, 80, 0.7)
        for i, m in enumerate(MOBILES[:2]):
            T(1550, 46 + i * 28, ("Mob. " if i == 0 else "") + m, 11.5, "Helvetica-Bold", LINE, "r")
        if os.path.exists(LOGO):
            c.drawImage(ImageReader(LOGO), X(56), Y(286), 196 * KX, 196 * KX, preserveAspectRatio=True, anchor="c", mask="auto")
        # company naam: orange, gehri outline (photo jaisa)
        nm = COMPANY.upper(); nsz = 50
        while W(nm, "Times-Bold", nsz) > 1050 and nsz > 24:
            nsz -= 1
        c.saveState()
        c.setFillColorRGB(*HEAD); c.setStrokeColorRGB(*HEAD); c.setLineWidth(0.9)
        tx = c.beginText(); tx.setTextRenderMode(2); tx.setFont("Times-Bold", nsz); tx.setCharSpace(0.8)
        tx.setTextOrigin(X(845) - (stringWidth(nm, "Times-Bold", nsz) + 0.8 * (len(nm) - 1)) / 2, Y(168)); tx.textOut(nm)
        c.drawText(tx); c.restoreState()
        if TAGLINE:
            T(845, 212, TAGLINE.upper(), 13.5, "Helvetica-Bold", LINE, "c", maxw=1000)
        T(845, 246, ADDRESS, 11.5, "Helvetica", LINE, "c", maxw=1050)
        if EMAIL:
            T(845, 276, "Email : " + EMAIL, 11, "Helvetica", LINE, "c", maxw=900)
        T(1550, 278, copy_title, 13, "Times-Bold", RED, "r")

        # ---------------- caution / consignment note ----------------
        T(260, 304, "CAUTION", 10, "Helvetica", LINE, "c")
        for i, ln in enumerate(("This Consignment will not be detained diverted re-",
                                "routed re-booked without Consignee Bank's written",
                                "permission. will be delivered at the destination.")):
            T(42, 326 + i * 19, ln, 8.6, "Helvetica", LINE)
        R(42, 382, 478, 500, 1.0, fill=(PINKL if tint else None))
        R(52, 390, 468, 420, 0.8)
        T(260, 412, "CONSIGNMENT NOTE", 10.5, "Helvetica", LINE, "c")
        T(62, 460, "NO.:", 10.5, "Helvetica", LINE)
        T(128, 462, d["lr_no"], 17, "Helvetica-Bold", RED, maxw=170)
        T(310, 448, "Date:", 10.5, "Helvetica", LINE)
        T(310, 486, dd, 13, "Helvetica-Bold", INK, maxw=160)
        L(300, 420, 300, 500, 0.8)

        # ---------------- insurance ----------------
        T(705, 304, "AT OWNER'S RISK", 10, "Helvetica", LINE, "c")
        R(492, 314, 918, 500, 1.0)
        R(640, 318, 770, 344, 0.8)
        T(705, 337, "INSURANCE", 10, "Helvetica", LINE, "c")
        T(502, 366, "The customer has stated that", 9.5, "Helvetica", LINE)
        for i, (lab, key) in enumerate((("He has not Insured the Consignment  OR", "Not Insured"),
                                         ("He has Insured the Consignment", "Insured"))):
            yy = 390 + i * 24
            T(512, yy, "\u2022", 10, "Helvetica", LINE); T(528, yy, lab, 9.5, "Helvetica", LINE)
            if ins == key:   # chuna hua - neeli syahi se tick
                p_ = c.beginPath(); p_.moveTo(X(870), Y(yy - 8)); p_.lineTo(X(882), Y(yy + 2)); p_.lineTo(X(905), Y(yy - 22))
                c.setStrokeColorRGB(*INK); c.setLineWidth(2.2); c.setLineCap(1); c.drawPath(p_, stroke=1, fill=0); c.setLineCap(0)
        field("Company", 502, 440, 908, d.get("ins_company"), 10.5, 9.5)
        _pw = W("Policy No.", "Helvetica", 9.5); _dw = W("Date", "Helvetica", 9.5)
        T(502, 466, "Policy No.", 9.5, "Helvetica", LINE); dots(506 + _pw, 745, 470)
        T(512 + _pw, 463, d.get("ins_policy", ""), 10.5, "Helvetica-Bold", INK, maxw=745 - 516 - _pw)
        T(752, 466, "Date", 9.5, "Helvetica", LINE); dots(756 + _dw, 908, 470)
        T(762 + _dw, 463, d.get("ins_date", ""), 10.5, "Helvetica-Bold", INK, maxw=908 - 766 - _dw)
        field("Risk", 502, 491, 908, d.get("ins_risk"), 10.5, 9.5)

        # ---------------- service tax + notice ----------------
        T(1240, 304, "Service Tax will be paid by", 10, "Helvetica", LINE, "c")
        st_x = 1240 - W("CONSIGNOR / CONSIGNEE", "Helvetica-Bold", 10.5) / 2
        T(st_x, 328, "CONSIGNOR / CONSIGNEE", 10.5, "Helvetica-Bold", LINE)
        if payer in GST_PAYERS:   # jo dega uske naam par gol ghera
            w1 = W("CONSIGNOR", "Helvetica-Bold", 10.5)
            if payer == "Consignor":
                circle_word(st_x + w1 / 2, 323, w1, 32)
            else:
                w0 = W("CONSIGNOR / ", "Helvetica-Bold", 10.5); w2 = W("CONSIGNEE", "Helvetica-Bold", 10.5)
                circle_word(st_x + w0 + w2 / 2, 323, w2, 32)
        R(930, 340, 1556, 500, 1.0)
        T(1243, 358, "NOTICE", 10, "Helvetica", LINE, "c")
        notice = ("The Consignment covered by this set of special Lorry Receipt from shall be stored at the destination "
                  "under the control of the Transport Operator and shall be delivered to or to the order of the Consignee "
                  "Bank whole name is mentioned in the Lorry Receipt. It will under no circumstance be delivered to any one "
                  "without the written authority from the Consignee Bank or its order endorsed on the consignee copy or on a "
                  "seperate letter of authority.")
        for i, ln in enumerate(simpleSplit(notice, "Helvetica", 8.6, (1546 - 940) * KX)[:7]):
            T(940, 382 + i * 18.6, ln, 8.6, "Helvetica", LINE)

        # ---------------- consignor / consignee ----------------
        def party(lab, y, name, addr, gst):
            T(42, y, lab, 10.5, "Helvetica", LINE)
            x1 = 42 + W(lab, "Helvetica", 10.5) + 6
            dots(x1, 915, y + 4)
            T(x1 + 8, y - 3, name, 13, "Helvetica-Bold", INK, maxw=915 - x1 - 12)
            y2 = y + 46
            gx = 560
            dots(42, gx - 6, y2 + 4)
            T(52, y2 - 3, addr, 12, "Helvetica-Bold", INK, maxw=gx - 66)
            T(gx, y2, "GSTIN:", 10.5, "Helvetica", LINE)
            gx1 = gx + W("GSTIN:", "Helvetica", 10.5) + 4
            dots(gx1, 915, y2 + 4)
            T(gx1 + 6, y2 - 3, gst, 11.5, "Helvetica-Bold", INK, maxw=915 - gx1 - 10)
        party("Consignor", 540, d["consignor"], d.get("cnor_addr", ""), str(d.get("consignor_gst") or "").strip().upper())
        party("Consignee", 638, d["consignee"], d.get("cnee_addr", ""), str(d.get("consignee_gst") or "").strip().upper())
        # right box: Truck, Driver, Driver Mob., From, To
        R(930, 508, 1556, 692, 1.0)
        rows_r = (("Truck No.", d.get("truck", ""), 13.5), ("Driver", d.get("driver_name", ""), 12.5),
                  ("Driver Mob.", d.get("driver_mobile", ""), 12.5), ("From :", d.get("frm", ""), 13.5), ("To :", d.get("to", ""), 13.5))
        rh = (692 - 508) / len(rows_r)
        for i, (lab, val, vs) in enumerate(rows_r):
            y1 = 508 + i * rh
            if i:
                L(930, y1, 1556, y1, 0.7)
            T(942, y1 + rh / 2 + 6, lab, 10.5, "Helvetica", LINE)
            T(1080, y1 + rh / 2 + 6, val, vs, "Helvetica-Bold", INK, maxw=1546 - 1080)

        # ---------------- goods table ----------------
        TT, TS, TH, TB = 704, 740, 776, 1052   # top, sub-heading line, heading bottom, body bottom
        XP, XM, XD, XA, XC, XR, XRS, XPS, XE = 42, 178, 300, 838, 946, 1052, 1160, 1488, 1556
        R(XP, TT, XE, TB, 1.1, fill=(PINKL if tint else None))
        L(XP, TH, XE, TH, 1.0)
        for x in (XM, XD, XA, XR, XRS):
            L(x, TT, x, TB, 1.0)
        L(XC, TS, XC, TB, 1.0); L(XPS, TS, XPS, TB, 1.0)
        L(XA, TS, XR, TS, 1.0); L(XRS, TS, XE, TS, 1.0)
        T((XP + XM) / 2, 746, "Packages", 10.5, "Helvetica", LINE, "c")
        T((XM + XD) / 2, 734, "Method", 10.5, "Helvetica", LINE, "c"); T((XM + XD) / 2, 758, "of Packing", 10.5, "Helvetica", LINE, "c")
        T((XD + XA) / 2, 734, "DESCRIPTION (said to contain)", 10.5, "Helvetica", LINE, "c")
        T((XA + XR) / 2, 730, "WEIGHT", 10.5, "Helvetica", LINE, "c")
        T((XA + XC) / 2, 766, "Actual", 10.5, "Helvetica", LINE, "c"); T((XC + XR) / 2, 766, "Charged", 10.5, "Helvetica", LINE, "c")
        T((XR + XRS) / 2, 730, "RATE", 10.5, "Helvetica", LINE, "c"); T((XR + XRS) / 2, 758, "Per MT", 10.5, "Helvetica", LINE, "c")
        T((XRS + XPS) / 2, 766, "Rs.", 10.5, "Helvetica", LINE, "c"); T((XPS + XE) / 2, 766, "P.", 10.5, "Helvetica", LINE, "c")
        # "Freight To pay/TBB/Paid" - jo freight type hai us par gol ghera
        parts = ["Freight To pay", " / ", "TBB", " / ", "Paid"]
        fsz = 10.5; tw = sum(W(p, "Helvetica", fsz) for p in parts)
        x0 = (XRS + XE) / 2 - tw / 2
        ft = (d.get("ftype") or "").strip().lower()
        for p in parts:
            pw = W(p, "Helvetica", fsz)
            T(x0, 730, p, fsz, "Helvetica", LINE)
            word = "To pay" if p == "Freight To pay" else p
            if word.lower() == ft:
                ww = W(word, "Helvetica", fsz)
                circle_word(x0 + pw - ww / 2, 726, ww, 28)
            x0 += pw
        # rate + freight type (pehli patli line), phir charges
        R0 = TH + 44
        L(XR, R0, XE, R0, 0.8)
        T((XR + XRS) / 2, TH + 30, rate_txt(d), 12, "Helvetica-Bold", INK, "c", maxw=XRS - XR - 8)
        T((XRS + XPS) / 2, TH + 30, (d.get("ftype") or "").upper(), 13, "Helvetica-Bold", INK, "c", maxw=XPS - XRS - 10)
        bal = (total - adv) if (total or adv) else 0
        charges = [("Freight", d.get("freight")), ("St. Charges", d.get("stch")), ("Gen. Charges", d.get("gench")),
                   ("TOTAL", f"{total:g}" if total else ""), ("Advance", d.get("advance")),
                   ("BALANCE", f"{bal:g}" if (total or adv) else "")]
        chh = (TB - R0) / len(charges)
        for i, (lab, val) in enumerate(charges):
            y1 = R0 + i * chh
            if i:
                L(XR, y1, XE, y1, 0.8)
            ym = y1 + chh / 2 + 6
            bold = lab in ("TOTAL", "BALANCE")
            big = lab == "TOTAL"   # TOTAL bada aur bold
            T(XR + 10, ym + (2 if big else 0), lab, 15 if big else (10.5 if bold else 10), "Helvetica-Bold" if bold else "Helvetica", LINE, maxw=XRS - XR - 14)
            rs, ps = _rs_ps(val)
            T(XPS - 10, ym + (2 if big else 0), rs, 19 if big else (13.5 if bold else 13), "Helvetica-Bold", INK, "r", maxw=XPS - XRS - 16)
            T((XPS + XE) / 2, ym, ps, 11, "Helvetica-Bold", INK, "c")
        # weight
        T((XA + XC) / 2, TH + 120, wtxt(d, "weight"), 13, "Helvetica-Bold", INK, "c", maxw=XC - XA - 8)
        T((XC + XR) / 2, TH + 120, wtxt(d, "cweight"), 13, "Helvetica-Bold", INK, "c", maxw=XR - XC - 8)
        # items
        foot_lines = []
        if d.get("ewaybill"):
            foot_lines.append(("E-Way Bill No. : ", d.get("ewaybill")))
        if BANK or ACNO:
            foot_lines.append(("Our Bank : ", ", ".join(x for x in (BANK, BRANCH) if x)))
            foot_lines.append(("", " ".join(x for x in ((f"A/c. No. {ACNO}" if ACNO else ""), (f"IFSC : {IFSC}" if IFSC else "")) if x).replace(" IFSC", ", IFSC")))
        n = max(len(items), 1)
        ylim = TB - 16 - 30 * len(foot_lines) - (8 if foot_lines else 0)   # aakhri item ki line yahan tak
        two = n <= 3                                                     # kam item ho to description 2 line mein
        y0 = TH + 40
        h = min(70 if two else 46, (ylim - y0) / max(n - (0 if two else 1), 1))
        fs = max(7.5, min(13, h * KY * (0.42 if two else 0.8)))
        y = y0
        for it in items:
            lines = (hsplit(it["descr"], "Helvetica-Bold", fs, (XA - XD - 30) * KX)[:2] if two else [it["descr"]]) or [""]
            T((XP + XM) / 2, y, it["packages"], fs, "Helvetica-Bold", INK, "c", maxw=XM - XP - 10)
            # Method of Packing: bada font, zaroorat ho to 2-3 line mein (chhota nahi)
            _pk = re.sub(r"(\d)([A-Za-z])", r"\1 \2", re.sub(r"\s+", " ", str(it["packing"] or "")).strip())
            _grp = [g_.strip(" ,") for g_ in re.split(r"\s*,\s*|\s+(?=\d)", _pk) if g_.strip(" ,")]
            _mx = 3 if n <= 2 else max(1, min(3, int((h * KY) // (fs * 1.2))))
            _pf = fs
            while True:   # thoda chhota font chalega, par 2-3 line mein poora aaye
                _pls = [ln_ for g_ in _grp for ln_ in (hsplit(g_, "Helvetica-Bold", _pf, (XD - XM - 10) * KX) or [g_])]
                if len(_pls) <= _mx or _pf <= fs * 0.7:
                    break
                _pf -= 0.5
            if len(_pls) > _mx:
                _pls = _pls[:_mx - 1] + [" ".join(_pls[_mx - 1:])]
            for k_, ln in enumerate(_pls):
                T((XM + XD) / 2, y + k_ * fs * 1.2 / KY, ln, _pf, "Helvetica-Bold", INK, "c", maxw=XD - XM - 10)
            for k_, ln in enumerate(lines):
                T(XD + 18, y + k_ * fs * 1.25 / KY, ln, fs, "Helvetica-Bold", INK, maxw=XA - XD - 30)
            y += h
        for i, (lab, val) in enumerate(foot_lines):
            yy = TB - 14 - (len(foot_lines) - 1 - i) * 30
            T(XD + 14, yy, lab, 10, "Helvetica-Bold", LINE)
            T(XD + 14 + W(lab, "Helvetica-Bold", 10), yy, val, 10.5, "Helvetica-Bold", INK, maxw=XA - XD - 30 - W(lab, "Helvetica-Bold", 10))

        # ---------------- footer ----------------
        field("Invoice No.", 42, 1098, 420, d.get("invoice", ""), 12)
        field("Value", 440, 1098, 820, d.get("value", ""), 12)
        T(42, 1168, "Goods accepted for carriage on the terms and conditions printed overleaf.", 9.5, "Helvetica", LINE)
        try:    # QR code (scan karne par LR khulta hai)
            mat = qr_matrix(lr_qr_payload(d)); nq = len(mat); qs = 104.0; cq = qs / nq; qx, qy = 870, 1066
            c.setFillColorRGB(1, 1, 1); c.rect(X(qx - 3), Y(qy + qs * KX / KY + 3), (qs + 6) * KX, (qs + 6) * KX, stroke=0, fill=1)
            c.setFillColorRGB(0, 0, 0)
            for r_, row_ in enumerate(mat):
                for k_, v_ in enumerate(row_):
                    if v_:
                        c.rect(X(qx + k_ * cq), Y(qy + (r_ + 1) * cq * KX / KY), cq * KX + 0.15, cq * KX + 0.15, stroke=0, fill=1)
            T(qx + qs + 12, 1110, "Scan to", 8, "Helvetica-Bold", LINE); T(qx + qs + 12, 1130, "open LR", 8, "Helvetica-Bold", LINE)
        except Exception:
            pass
        T(1550, 1082, "For, " + COMPANY.upper(), 12, "Times-Bold", HEAD, "r", maxw=440)
        if d.get("sign", True) and os.path.exists(SEAL):
            c.drawImage(ImageReader(SEAL), X(1170), Y(1150), (1550 - 1170) * KX, (1150 - 1088) * KY,
                        preserveAspectRatio=True, anchor="e", mask="auto")
        elif d.get("sign", True) and os.path.exists(SIGN):
            c.drawImage(ImageReader(SIGN), X(1300), Y(1158), 240 * KX, 70 * KY, preserveAspectRatio=True, anchor="c", mask="auto")
        dots(1180, 1550, 1150)
        T(1550, 1172, "Signature of Booking Official", 10, "Helvetica", LINE, "r")
        c.showPage()
    c.save()
    return buf.getvalue()
'''
exec(compile(_PDF_SRC, 'pdf_code', 'exec'), globals())

def prep_png(data, ink=None, max_w=700):
    """Logo/signature ki photo ko transparent PNG banata hai (light ya kaale background se)."""
    from PIL import Image, ImageFilter, ImageDraw
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.width > 1100:
        im = im.resize((1100, int(im.height * 1100 / im.width)), Image.LANCZOS)
    if im.mode in ("RGBA", "LA") and im.getchannel("A").getextrema()[0] < 250:
        out = im.convert("RGBA")
    else:
        g = im.convert("L")
        mean = g.resize((1, 1), Image.BOX).getpixel((0, 0))
        if mean > 100:      # halka background (safed/copy ka kaagaz), gehri lakeer
            import numpy as np
            a = np.asarray(im.convert("RGB")).astype(np.float32)
            gg = a.mean(axis=2)
            gi = Image.fromarray(gg.astype(np.uint8))
            bg = np.asarray(gi.filter(ImageFilter.MaxFilter(23)).filter(ImageFilter.GaussianBlur(18))).astype(np.float32)
            al = np.clip((np.clip(bg - gg, 0, 255) - 38) / 45.0, 0, 1)
            al = al ** 0.7                               # halki lakeer thodi gehri
            strong = al > 0.8
            if ink:
                col = tuple(ink)                         # signature: tay kiya hua ink rang
            else:                                        # logo: photo ka apna rang (aam taur par kaala)
                col = tuple(int(x) for x in (np.median(a[strong], axis=0) if strong.sum() > 50 else (0, 0, 0)))
            out = Image.new("RGBA", im.size, col + (0,))
            out.putalpha(Image.fromarray((al * 255).astype(np.uint8)))
        else:               # kaala background, patli outline wali lakeer
            mask = g.point(lambda v: 255 if v > 8 else 0).filter(ImageFilter.MaxFilter(3))
            fl = mask.copy()
            ImageDraw.floodfill(fl, (0, 0), 128)
            filled = fl.point(lambda v: 0 if v == 128 else 255).filter(ImageFilter.MinFilter(3))
            alpha = filled.filter(ImageFilter.GaussianBlur(1.2))
            out = Image.new("RGBA", im.size, tuple(ink or (10, 25, 140)) + (0,))
            out.putalpha(alpha)
    box = out.getchannel("A").point(lambda v: 255 if v > 20 else 0).getbbox()
    if box:
        m = 6
        out = out.crop((max(0, box[0] - m), max(0, box[1] - m), min(out.width, box[2] + m), min(out.height, box[3] + m)))
    if out.width > max_w:
        out = out.resize((max_w, int(out.height * max_w / out.width)), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()

# ---------- WhatsApp par PDF bhejna (Meta WhatsApp Cloud API) ----------
def wa_ready():
    return bool(S.get("WA_TOKEN") and S.get("WA_PHONE_ID"))

def wa_number(raw):
    n = "".join(ch for ch in str(raw or "") if ch.isdigit())
    return "91" + n if len(n) == 10 else n

def send_wa(pdf_bytes, fname, to, caption, summary):
    """PDF ko WhatsApp par bhejta hai. WA_TEMPLATE ho to approved template (kabhi bhi chalta hai),
    warna seedha document (sirf tab jab samne wale ne pichhle 24 ghante mein business number ko message kiya ho)."""
    import requests
    ver = S.get("WA_API_VERSION", "v25.0")
    base = f"https://graph.facebook.com/{ver}/{S['WA_PHONE_ID']}"
    head = {"Authorization": "Bearer " + str(S["WA_TOKEN"])}
    r = requests.post(base + "/media", headers=head, timeout=60,
                      data={"messaging_product": "whatsapp", "type": "application/pdf"},
                      files={"file": (fname, pdf_bytes, "application/pdf")})
    if r.status_code >= 300:
        raise RuntimeError("PDF upload fail: " + r.text[:300])
    media_id = r.json()["id"]
    to = wa_number(to)
    if S.get("WA_TEMPLATE"):
        msg = {"messaging_product": "whatsapp", "to": to, "type": "template",
               "template": {"name": S["WA_TEMPLATE"], "language": {"code": S.get("WA_LANG", "en")},
                            "components": [
                                {"type": "header", "parameters": [{"type": "document", "document": {"id": media_id, "filename": fname}}]},
                                {"type": "body", "parameters": [{"type": "text", "text": summary}]}]}}
    else:
        msg = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "document",
               "document": {"id": media_id, "filename": fname, "caption": caption}}
    r = requests.post(base + "/messages", headers=head, json=msg, timeout=60)
    if r.status_code >= 300:
        raise RuntimeError(r.text[:400])
    return r.json()

def wa_after_download(pdf_bytes, fname, to, caption, summary):
    try:
        send_wa(pdf_bytes, fname, to, caption, summary)
        st.session_state["msg2"] = ("success", f"PDF WhatsApp par {wa_number(to)} ko bhej diya gaya.")
    except Exception as e:
        st.session_state["msg2"] = ("error", f"WhatsApp par nahi gaya: {e}")

MIME = {"wav": "audio/wav", "mp3": "audio/mp3", "m4a": "audio/aac", "aac": "audio/aac",
        "ogg": "audio/ogg", "opus": "audio/ogg", "oga": "audio/ogg", "flac": "audio/flac"}

def do_fill():
    ss = st.session_state
    text = ss.get("spoken", "").strip()
    g = ss.get("audio_gen", 0)
    up, mic = ss.get(f"upl_{g}"), ss.get(f"mic_{g}")
    src = up or mic
    try:
        if not (S.get("GEMINI_API_KEY") or S.get("ANTHROPIC_API_KEY")):
            ss["msg"] = ("error", "API key nahi mili. .streamlit/secrets.toml mein GEMINI_API_KEY daalein, phir app dobara chalayein. Tab tak form haath se bhar sakte hain.")
            return
        if src is not None:
            data = src.getvalue()
            h = hash(data)
            if ss.get("last_audio") != h or not text:
                ext = (src.name.rsplit(".", 1)[-1].lower() if up else "wav")
                mime = MIME.get(ext, "audio/wav")
                fname = "voice." + ("ogg" if ext in ("opus", "oga") else ext)
                ss["spoken"] = text = transcribe(data, mime, fname)
                ss["last_audio"] = h
        if not text:
            ss["msg"] = ("warning", "Pehle bolein, audio file upload karein ya likhein.")
            return
        filled = apply(extract(text))
        empty = [LABEL[k] for k in CORE_KEYS if not ss["f_" + k]]
        if not get_items(ss):
            empty.insert(0, "Items")
        if filled:
            m = f"{len(filled)} field bhare: " + ", ".join(filled) + "."
            if empty:
                m += " Baaki haath se bharein: " + ", ".join(empty) + "."
            ss["msg"] = ("success", m + " Check karke theek karein.")
        else:
            ss["msg"] = ("warning", "Awaaz/text mein koi field nahi mila. Form haath se bhar sakte hain, ya dobara bolkar dekhein.")
    except Exception as e:
        ss["msg"] = ("error", f"Error: {e}")

def add_item():
    if st.session_state["n_items"] < MAXI:
        st.session_state["n_items"] += 1

def del_item():
    n = st.session_state["n_items"]
    if n > 1:
        for p in ("ipk", "ipack", "idesc"):
            st.session_state[f"f_{p}_{n - 1}"] = ""
        st.session_state["n_items"] = n - 1

def _lr_key_del(key):
    """Edit mein LR ka number badla (ya purane number mein space tha) to purani entry hatao."""
    sb = _sb()
    if sb:
        import requests
        _chk(requests.delete(sb[0] + "/rest/v1/" + SB_TABLE, headers=sb[1], params={"lr_no": "eq." + str(key)}, timeout=20))
    else:
        with db() as c:
            c.execute("delete from lr where lr_no=?", (str(key),))
    st.cache_data.clear()


def save_current(d, auto=False):
    """LR ko save/update karta hai. auto=True: PDF download par apne aap."""
    ss = st.session_state
    no = str(d.get("lr_no", "")).strip()
    d = dict(d, lr_no=no)   # LR number ke aage-peeche ka space hata do
    _old_edit = ss.get("edit_lr")
    if not no or not d["consignor"] or not d["consignee"]:
        ss["msg2"] = ("warning" if auto else "error", "LR No, Consignor aur Consignee zaroori hain" + (" - isliye LR save nahi hua." if auto else "."))
        return False
    try:
        if lr_exists(no) and _norm_no(_old_edit) != _norm_no(no):
            ss["msg2"] = ("error", f"LR {no} pehle se saved hai, naya save nahi hua. LR number badlein, ya 'Saved LR' se use edit karein.")
            return False
        was = _norm_no(_old_edit) == _norm_no(no)
        lr_save(d)
        if str(_old_edit or "").strip() and str(_old_edit) != no:   # number badla / purane mein space tha
            try:
                _lr_key_del(_old_edit)
            except Exception:
                pass
        ss["edit_lr"] = no
        ss["msg2"] = ("success", f"LR {no} " + ("update ho gaya." if was else "save ho gaya."))
        return True
    except Exception as e:
        ss["msg2"] = ("error", f"LR save nahi hua: {e}")
        return False

def dl_cb(d, *wa):
    if save_current(d, auto=True) and wa:
        wa_after_download(*wa)

def save_print_cb(d):
    """'Save + Print': pehle save, phir print (save hone par hi)."""
    if save_current(d):
        st.session_state["autoprint"] = ("lr", str(d.get("lr_no", "")).strip())

def _cmp_pack(d):
    o = lr_pack(d); o.pop("bill", None)
    return json.dumps(o, ensure_ascii=False, sort_keys=True, default=str)

def lr_saved_same(d):
    """Form ka LR bilkul waisa hi saved hai? (tabhi Print dikhate hain)"""
    try:
        old = lr_get(str(d.get("lr_no", "")).strip())
        return bool(old) and _cmp_pack(old) == _cmp_pack(d)
    except Exception:
        return False

def lr_save_problem(d):
    """Save kyon nahi ho sakta - khaali to sab theek."""
    no = str(d.get("lr_no", "")).strip()
    miss = [n for n, k in (("LR No", "lr_no"), ("Consignor", "consignor"), ("Consignee", "consignee")) if not str(d.get(k, "") or "").strip()]
    if miss:
        return "Pehle bharein: " + ", ".join(miss)
    if _norm_no(no) in lr_numbers() and _norm_no(st.session_state.get("edit_lr")) != _norm_no(no):
        return f"LR {no} pehle se saved hai - LR number badlein, ya 'Saved LR' se edit karein"
    return ""

def edit_lr_cb(d):
    for _pick_clear_ in ("consignor", "consignee", "frm", "to"):
        st.session_state["pick_" + _pick_clear_] = None
    ss = st.session_state
    for k in KEYS:
        ss["f_" + k] = str(d.get(k, "") or "")
    items = d.get("items") or []
    ss["n_items"] = max(1, min(len(items), MAXI))
    for i in range(MAXI):
        it = items[i] if i < len(items) else {}
        ss[f"f_ipk_{i}"] = str(it.get("packages", "") or "")
        ss[f"f_ipack_{i}"] = str(it.get("packing", "") or "")
        ss[f"f_idesc_{i}"] = str(it.get("descr", "") or "")
    ss["f_ftype"] = d.get("ftype") if d.get("ftype") in ("TBB", "To Pay", "Paid") else "TBB"
    ss["f_gst_payer"] = d.get("gst_payer") if d.get("gst_payer") in GST_PAYERS else "Consignor"
    ss["f_insured"] = d.get("insured") if d.get("insured") in INS_OPTS else ""
    ss["f_copies"] = [x for x in (d.get("copies") or []) if x in COPY_LIST] or list(ALL_COPIES)
    ss["f_runit"] = d.get("runit") if d.get("runit") in RATE_UNITS else ("FIXED" if d.get("wunit") == "Fixed" else "MT")
    ss["f_weight"] = wtxt(d, "weight")
    ss["f_sign"] = bool(d.get("sign", True))
    gm = gst_master()
    ss["f_cnor_gst"] = d.get("consignor_gst") or gm.get(_pkey(d.get("consignor")), "")
    ss["f_cnee_gst"] = d.get("consignee_gst") or gm.get(_pkey(d.get("consignee")), "")
    for _k in ("f_cnor_gst", "f_cnee_gst", "f_cnor_addr", "f_cnee_addr"):
        ss["_auto_" + _k] = ss.get(_k, "")
    try:
        ss["f_date"] = dt.date.fromisoformat(str(d.get("date")))
    except ValueError:
        ss["f_date"] = dt.date.today()
    ss["edit_lr"] = d["lr_no"]
    ss["page"] = "Naya LR"

@st.fragment
def _party_block():
    """Consignor/Consignee aur From/To: dropdown chunne par sirf ye hissa dobara chalta hai - jaldi select hota hai."""
    for who, gk, ak in (("consignor", "f_cnor_gst", "f_cnor_addr"), ("consignee", "f_cnee_gst", "f_cnee_addr")):
        # Dropdown: saved party chunein (type karke dhoondhein) ya naya naam likhein
        _cur = st.session_state.get("f_" + who)
        if not str(_cur or "").strip():
            st.session_state["f_" + who] = None
        _pn = party_names(); _np = len(_pn)
        if _cur and str(_cur).strip() and _cur not in _pn:
            _pn = [_cur] + _pn
        st.selectbox(f"{who.capitalize()}  ▼ ({_np} saved party)", _pn, key="f_" + who,
                     accept_new_options=True, placeholder="Party chunein ya naya naam likhein",
                     on_change=_party_gst_cb, args=(who,),
                     help="List se saved party chunein - GSTIN aur city apne aap bhar jaayenge. Nayi party ho to naam likh kar Enter dabayein.")
        n1, n2 = st.columns([2, 1])
        n1.text_input(f"{who.capitalize()} - city / address (doosri line)", key=ak, placeholder="jaise Raipur")
        n2.text_input(f"{who.capitalize()} GSTIN", key=gk, on_change=_gst_upper_cb, args=(gk,),
                      placeholder="ek baar daalne par yaad rahega")
        if str(st.session_state.get(gk, "")).strip() and st.session_state.get(gk) == st.session_state.get("_auto_" + gk):
            n2.caption("✅ Saved party se apne aap bhara")
        g = str(st.session_state.get(gk, "")).strip()
        if g and not GSTIN_RE.match(g):
            n2.caption("⚠️ GSTIN sahi nahi lag raha (15 akshar, jaise 22AAACJ7097D1ZQ)")
    c1, c2 = st.columns(2)
    _pl = place_names()
    for _col, _k, _lab in ((c1, "frm", "From"), (c2, "to", "To")):   # purani jagah list se chunein ya nayi likhein
        _cur = st.session_state.get("f_" + _k)
        if not str(_cur or "").strip():
            st.session_state["f_" + _k] = None
        _opts = ([_cur] if _cur and str(_cur).strip() and _cur not in _pl else []) + _pl
        _col.selectbox(f"{_lab} ▼", _opts, key="f_" + _k, accept_new_options=True, placeholder="Jagah chunein ya likhein")
    _okp = all(str(st.session_state.get("f_" + _w) or "").strip() for _w in ("consignor", "consignee"))
    if not st.session_state.get("_pb_full") and st.session_state.get("_pb_okp") != _okp:
        st.session_state["_pb_okp"] = _okp
        st.rerun()   # dono party bhar gaye/khaali hue: poora page taaza (Save button chalu/band)
    st.session_state["_pb_okp"] = _okp

def reset_form():
    for _pick_clear_ in ("consignor", "consignee", "frm", "to"):
        st.session_state["pick_" + _pick_clear_] = None
    st.session_state["edit_lr"] = None
    st.session_state["n_items"] = 1
    for i in range(MAXI):
        for p in ("ipk", "ipack", "idesc"):
            st.session_state[f"f_{p}_{i}"] = ""
    for k in KEYS:
        st.session_state["f_" + k] = ""
    st.session_state["f_ftype"] = "TBB"
    st.session_state["f_gst_payer"] = "Consignor"
    st.session_state["f_insured"] = ""
    st.session_state["f_runit"] = "MT"
    st.session_state["f_cnor_gst"] = ""; st.session_state["f_cnee_gst"] = ""
    st.session_state["spoken"] = ""
    st.session_state["last_audio"] = None
    # mic recording aur upload ki hui file bhi hatao: naya key = naya khaali widget
    _g = st.session_state.get("audio_gen", 0)
    for _k in (f"mic_{_g}", f"upl_{_g}"):
        st.session_state.pop(_k, None)
    st.session_state["audio_gen"] = _g + 1

# ---------- QR viewer: QR scan karne par LR khulta hai ----------
if "lr" in st.query_params:
    try:
        _d = lr_from_token(str(st.query_params["lr"]))
        st.title("🚚 " + (cfg("COMPANY_NAME") or "LR"))
        st.subheader(f"LR No: {_d['lr_no']}")
        _pdf = make_pdf(_d)
        _png = pdf_to_png(_pdf)
        if _png:
            st.image(_png, use_container_width=True)
        else:
            st.info(f"{_d['frm']} se {_d['to']} | {_d['consignor']} -> {_d['consignee']} | Truck {_d['truck']}")
        st.download_button("📄 LR PDF download karein", _pdf, file_name=pdf_name(_d), mime="application/pdf",
                           use_container_width=True, type="primary")
    except Exception:
        st.error("Ye LR link sahi nahi hai ya badal diya gaya hai. Nayi QR scan karein.")
    st.stop()


# ---------- BILL (National Freight Carriers ka freight bill - peeli bill jaisa format) ----------
# GSTIN cancel hai, isliye bill par GST/tax nahi. Ek bill mein ek ya zyada bilty (LR) ki lines.
GST_STATES = {"01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh", "05": "Uttarakhand",
    "06": "Haryana", "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura", "17": "Meghalaya",
    "18": "Assam", "19": "West Bengal", "20": "Jharkhand", "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh",
    "24": "Gujarat", "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra", "29": "Karnataka", "30": "Goa",
    "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry", "35": "Andaman & Nicobar Islands",
    "36": "Telangana", "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory"}
MAX_BROWS = 8   # ek bill mein max bilty (LR) - A4 par fit
PAYERS = ["Consignor", "Consignee", "Third Party"]   # bill par "Payment By"

def state_of(gstin, fallback=""):
    """GSTIN ke pehle 2 ank se state code. Na ho to fallback code."""
    g = str(gstin or "").strip()
    code = g[:2] if len(g) >= 2 and g[:2].isdigit() else str(fallback or "")
    return code, GST_STATES.get(code, "")

def inr(x):
    """Indian style: 1,23,456.00"""
    v = round(float(x or 0) + 1e-9, 2)
    neg = v < 0; v = abs(v)
    whole, dec = f"{v:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = ",".join([head[max(0, i - 2):i] for i in range(len(head), 0, -2)][::-1])
        whole = head + "," + tail
    return ("-" if neg else "") + whole + "." + dec

_ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve",
         "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen", "Eighteen", "Nineteen"]
_TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]
def _w99(n):
    return _ONES[n] if n < 20 else (_TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else ""))
def _w999(n):
    h, r = divmod(n, 100)
    return ((_ONES[h] + " Hundred" + (" " if r else "")) if h else "") + (_w99(r) if r else "")
def words_in(n):
    n = int(n)
    if n == 0:
        return "Zero"
    out = []
    for div, name in ((10 ** 7, "Crore"), (10 ** 5, "Lakh"), (1000, "Thousand")):
        q, n = divmod(n, div)
        if q:
            out.append((words_in(q) if q > 99 else _w99(q)) + " " + name)
    if n:
        out.append(_w999(n))
    return " ".join(out)
def amount_words(x):
    v = round(float(x or 0) + 1e-9, 2)
    r, p = int(v), int(round((v - int(v)) * 100))
    return words_in(r) + " Rupees" + (f" and {words_in(p)} Paise" if p else "") + " Only"

def fmt_d(x):
    try:
        return dt.date.fromisoformat(str(x)).strftime("%d-%b-%y")
    except ValueError:
        return str(x or "")

def fmt_ds(x):
    """Bill par bilty ki date: 28/11/26."""
    try:
        return dt.date.fromisoformat(str(x)).strftime("%d/%m/%y")
    except ValueError:
        return str(x or "")

# ---- chhoti key-value jagah (online: Supabase special row, laptop: settings) ----
def kv_get(key):
    sb = _sb()
    if sb:
        import requests
        r = requests.get(sb[0] + "/rest/v1/" + SB_TABLE + f"?select=data&lr_no=eq.{key}", headers=sb[1], timeout=20)
        _chk(r)
        rows = r.json()
        return rows[0]["data"] if rows else ""
    with db() as c:
        r = c.execute("select v from settings where k=?", (key,)).fetchone()
    return r[0] if r and r[0] else ""

def kv_set(key, val):
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + "/rest/v1/" + SB_TABLE + "?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": key, "data": val, "updated": "2000-01-01T00:00:00Z"})
        _chk(r)
        return
    with db() as c:
        c.execute("insert or replace into settings values(?,?)", (key, val))

PARTY_KEY = "__BILL_PARTIES__"
PARTY_HIDDEN_KEY = "__PARTY_HIDDEN__"

@st.cache_data(ttl=120, show_spinner=False)
def _lr_parties():
    """Saved LR se saari parties (Consignor + Consignee) - naam, GSTIN, address (sabse nayi LR wala)."""
    out = {}
    try:
        rows = lr_all()
    except Exception:
        return out
    for r in rows:   # sabse naya pehle
        for who, ak in (("consignor", "cnor_addr"), ("consignee", "cnee_addr")):
            nm = str(r.get(who, "") or "").strip()
            if not nm:
                continue
            rec = out.setdefault(_pkey(nm), {"name": nm, "gstin": "", "addr": ""})
            if not rec["gstin"]:
                rec["gstin"] = str(r.get(who + "_gst", "") or "").strip().upper()
            if not rec["addr"]:
                rec["addr"] = str(r.get(ak, "") or "").strip()
        b = r.get("bill") or {}
        nm = str(b.get("buyer", "") or "").strip()
        if nm:
            rec = out.setdefault(_pkey(nm), {"name": nm, "gstin": "", "addr": ""})
            rec["gstin"] = rec["gstin"] or str(b.get("buyer_gstin", "") or "").strip().upper()
            rec["addr"] = rec["addr"] or str(b.get("buyer_addr", "") or "").strip()
    return out

def bill_parties():
    """Party list: yaad rakhi hui parties + saved LR/bill ki saari parties (purani LR wali bhi)."""
    try:
        p = json.loads(kv_get(PARTY_KEY) or "{}")
    except Exception:
        p = {}
    try:
        hidden = set(json.loads(kv_get(PARTY_HIDDEN_KEY) or "[]"))
    except Exception:
        hidden = set()
    try:
        have = {_pnorm(v.get("name") or k) for k, v in p.items()}
        for k, v in _lr_parties().items():
            nk = _pnorm(v["name"])
            if nk in hidden and nk not in have:   # Party List se hataayi gayi - wapas mat lao
                continue
            if nk in have:   # saved party mein GSTIN/address khaali ho to LR se bhar do
                kk = next(x for x, y in p.items() if _pnorm(y.get("name") or x) == nk)
                for f in ("gstin", "addr"):
                    if not p[kk].get(f) and v.get(f):
                        p[kk][f] = v[f]
            else:
                p[k] = dict(v); have.add(nk)
    except Exception:
        pass
    return p

def _party_store():
    """Sirf yaad rakhi hui list (save karne ke liye)."""
    try:
        return json.loads(kv_get(PARTY_KEY) or "{}")
    except Exception:
        return {}

def bill_party_save(name, addr, gstin, state="", tax=""):
    if not str(name).strip():
        return
    p = _party_store()
    key = next((k for k, v in p.items() if _pnorm(v.get("name") or k) == _pnorm(name)), _pkey(name))
    old = p.get(key, {})
    p[key] = {"name": str(name).strip(), "addr": addr, "gstin": str(gstin or old.get("gstin", "")).strip().upper(),
                      "state": state or old.get("state", ""), "tax": tax or old.get("tax", "")}
    kv_set(PARTY_KEY, json.dumps(p, ensure_ascii=False))

def bill_numbers(skip_lr=None, rows=None):
    out = {}
    try:
        for x in (rows if rows is not None else lr_all(True)):
            b = x.get("bill") or {}
            if b.get("inv_no") and _norm_no(x["lr_no"]) != _norm_no(skip_lr):
                out[_norm_no(b["inv_no"])] = x["lr_no"]
    except Exception:
        pass
    return out

def next_bill_no():
    pre = cfg("BILL_PREFIX", "")
    try:
        start = int(cfg("BILL_START", "1") or 1)
    except ValueError:
        start = 1
    nums = []
    for k in bill_numbers():
        if k.startswith(pre.upper()) and (m := re.search(r"(\d+)$", k)):
            nums.append(int(m.group(1)))
    return f"{pre}{max(nums + [start - 1]) + 1}"

def bill_row_from_lr(d):
    """LR se bill ki ek line: Bilty No + date, weight, rate, amount, descr (Ex. X to Y / Truck No)."""
    rate = rate_txt(d)
    if not rate and d.get("wunit") == "Fixed":
        rate = "Fixed"
    tot = lr_total(d)
    descr = f"Ex. {d.get('frm', '')} to {d.get('to', '')}".strip()
    if d.get("truck"):
        descr += f"\nTruck No - {d.get('truck')}"
    return {"lr_no": d.get("lr_no", ""), "lr_date": str(d.get("date", "")), "weight": wtxt(d, "weight"), "rate": rate,
            "amount": f"{tot:g}" if tot else "", "halting": "", "descr": descr}

def _bill_defaults_lr(d):
    """LR se bill ke shuru ke details."""
    who = "consignee" if str(d.get("ftype", "")).lower() == "to pay" else "consignor"   # To Pay = consignee dega
    return {"inv_no": next_bill_no(), "inv_date": str(dt.date.today()), "bill_to": who.capitalize(),
            "buyer": d.get(who, ""), "buyer_addr": d.get("cnor_addr" if who == "consignor" else "cnee_addr", ""),
            "buyer_gstin": d.get(who + "_gst", ""),
            "rows": [bill_row_from_lr(d)], "amt_recd": "", "sign": has_sign()}

def bill_defaults(d, *a, **k):
    """LR se bill ke shuru ke details (bina LR ho to sab khaali)."""
    b = _bill_defaults_lr(d, *a, **k)
    if is_nolr(d):
        if str(b.get("inv_no", "")).startswith(NOLR_PRE):   # bill no. LR no. se banta tha - bina LR mein naya number
            try:
                _u = {str((x.get("bill") or {}).get("inv_no", "")).strip().upper() for x in lr_all(True)}
            except Exception:
                _u = set()
            _n = 1
            while f"B-{_n}" in _u:
                _n += 1
            b["inv_no"] = f"B-{_n}"
        for k_ in ("buyer", "shipto", "dn", "disp_doc", "through", "dest", "vehicle", "descr", "qty", "amount", "rate", "lading"):
            if k_ in b:
                b[k_] = ""
        for k_ in ("buyer_addr", "buyer_gstin"):
            b[k_] = ""
        b["bill_to"] = "Third Party"
        b["rows"] = [{}]
    return b

def brow_total(r):
    return num(r.get("amount")) + num(r.get("halting"))

def bill_total(b):
    return sum(brow_total(r) for r in (b.get("rows") or []))

def bill_lrs(b):
    return [str(r.get("lr_no", "")).strip() for r in (b.get("rows") or []) if str(r.get("lr_no", "")).strip()]

def make_bill_pdf(d, b):
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase.pdfmetrics import stringWidth
    PW_, PH_ = 842.0, 595.0
    KX_, KY_ = PW_ / 1600.0, PH_ / 1200.0
    BLUE = (0.10, 0.12, 0.55)        # chhapa hua (bill jaisa neela)
    INK_ = (0.02, 0.10, 0.45)        # bhari hui details
    ORG = (0.86, 0.33, 0.07); OUTL = (0.45, 0.12, 0.02); REDN = (0.82, 0.08, 0.10)
    YEL = (1.0, 0.98, 0.80)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(PW_, PH_))
    c.setTitle(f"Bill {b.get('inv_no', '')}")
    X = lambda x: x * KX_
    Y = lambda y: PH_ - y * KY_
    def W(s, f, sz):
        return hwidth(s, f, sz) / KX_
    def T(x, y, s, sz=10, f="Helvetica", rgb=BLUE, al="l", maxw=None):
        s = str(s or "")
        if not s:
            return
        while maxw and hwidth(s, f, sz) > maxw * KX_ and sz > 4:
            sz -= 0.5
        if has_hindi(s):
            hdraw(c, X(x), Y(y), s, f, sz, rgb, al); return
        c.setFillColorRGB(*rgb); c.setFont(f, sz)
        _ = {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](X(x), Y(y), s)
    def L(x1, y1, x2, y2, w=0.9, dash=None):
        c.setStrokeColorRGB(*BLUE); c.setLineWidth(w)
        _ = c.setDash(*dash) if dash else c.setDash()
        c.line(X(x1), Y(y1), X(x2), Y(y2)); c.setDash()
    def dots(x1, x2, y):
        L(x1, y, x2, y, 0.6, [0.6, 2.2])

    COMPANY = cfg("COMPANY_NAME")
    tint = str(cfg("PAPER_TINT", "0")).strip().lower() in ("1", "true", "yes", "on")
    c.setFillColorRGB(*(YEL if tint else (1, 1, 1))); c.rect(0, 0, PW_, PH_, fill=1, stroke=0)
    c.setStrokeColorRGB(*BLUE); c.setLineWidth(1.4); c.roundRect(X(22), Y(1186), (1578 - 22) * KX_, (1186 - 14) * KY_, 5, stroke=1, fill=0)
    # ---- header ----
    yh = 50
    if cfg("GSTIN"):
        T(48, yh, "GSTIN : " + cfg("GSTIN"), 10.5, "Helvetica-Bold"); yh += 30
    if cfg("PAN"):
        T(48, yh, "PAN : " + cfg("PAN"), 11.5, "Times-Bold")
    if cfg("TOP_LINE"):
        T(800, 46, cfg("TOP_LINE").upper(), 11.5, "Helvetica-Bold", al="c")
    if cfg("JURISDICTION"):
        jt = f"Subject to {cfg('JURISDICTION')} Jurisdiction"
        T(800, 76, jt, 10, al="c"); jw = W(jt, "Helvetica", 10); L(800 - jw / 2, 80, 800 + jw / 2, 80, 0.7)
    blogo = LOGO_BILL if os.path.exists(LOGO_BILL) else LOGO
    if os.path.exists(blogo):
        c.drawImage(ImageReader(blogo), X(60), Y(290), 200 * KX_, 200 * KX_, preserveAspectRatio=True, anchor="c", mask="auto")
    nm = COMPANY.upper(); nsz = 50
    while W(nm, "Times-Bold", nsz) > 1050 and nsz > 24:
        nsz -= 1
    c.saveState()
    c.setFillColorRGB(*BLUE); c.setStrokeColorRGB(*BLUE); c.setLineWidth(0.9)
    tx = c.beginText(); tx.setTextRenderMode(2); tx.setFont("Times-Bold", nsz); tx.setCharSpace(0.8)
    tx.setTextOrigin(X(850) - (stringWidth(nm, "Times-Bold", nsz) + 0.8 * (len(nm) - 1)) / 2, Y(168)); tx.textOut(nm)
    c.drawText(tx); c.restoreState()
    if cfg("TAGLINE"):
        T(850, 212, cfg("TAGLINE").upper(), 13.5, "Helvetica-Bold", al="c", maxw=1000)
    T(850, 248, cfg("COMPANY_ADDRESS"), 11.5, al="c", maxw=1050)
    mob = ", ".join(m.strip() for m in cfg("MOBILES").split(",") if m.strip())
    contact = ", ".join(x for x in ((f"Mob. {mob}" if mob else ""), (f"E- Mail : {cfg('BILL_EMAIL')}" if cfg("BILL_EMAIL") else "")) if x)
    T(850, 282, contact, 11.5, al="c", maxw=1050)
    # ---- party + bill no ----
    T(48, 340, "M/s", 11, "Helvetica-Bold")
    dots(100, 1090, 344)
    T(110, 336, b.get("buyer", ""), 14, "Helvetica-Bold", INK_, maxw=975)
    addr = str(b.get("buyer_addr", "") or "").replace("\n", ", ")
    g_ = str(b.get("buyer_gstin", "") or "").strip()
    line2 = addr + (("   GSTIN: " + g_) if g_ else "")
    dots(48, 1090, 394)
    T(60, 386, line2, 12.5, "Helvetica-Bold", INK_, maxw=1025)
    T(1130, 340, "BILL No.", 11.5, "Helvetica-Bold")
    T(1270, 342, b.get("inv_no", ""), 18, "Helvetica-Bold", REDN, maxw=280)
    T(1130, 390, "Date", 11.5, "Helvetica-Bold")
    dots(1190, 1556, 394)
    T(1200, 386, fmt_ds(b.get("inv_date")).replace("/", "-") if b.get("inv_date") else "", 13, "Helvetica-Bold", INK_)
    pay = str(b.get("bill_to") or "").replace("Doosri party", "Third Party")
    if pay in PAYERS:   # Payment By : [Consignor] [Consignee] [Third Party] - jo chuna us par tick
        T(48, 436, "Payment By :", 11, "Helvetica-Bold")
        px = 48 + W("Payment By :", "Helvetica-Bold", 11) + 20
        for opt in PAYERS:
            c.setStrokeColorRGB(*BLUE); c.setLineWidth(0.9)
            c.rect(X(px), Y(440), 24 * KX_, 24 * KY_, stroke=1, fill=0)
            if opt == pay:
                p_ = c.beginPath(); p_.moveTo(X(px + 3), Y(428)); p_.lineTo(X(px + 10), Y(438)); p_.lineTo(X(px + 30), Y(408))
                c.setStrokeColorRGB(*INK_); c.setLineWidth(2.2); c.setLineCap(1); c.drawPath(p_, stroke=1, fill=0); c.setLineCap(0)
            T(px + 34, 436, opt.upper(), 11, "Helvetica-Bold" if opt == pay else "Helvetica", INK_ if opt == pay else BLUE)
            px += 34 + W(opt.upper(), "Helvetica-Bold", 11) + 40
    # ---- table ----
    XS = [36, 120, 455, 640, 810, 1035, 1250, 1564]   # S.No | Bilty No | Weight | Rate | Amount | Halting | Total
    TT, HB = 454, 506
    TOT_T, TOT_B = 960, 1018
    c.setStrokeColorRGB(*BLUE); c.setLineWidth(1.1)
    c.rect(X(XS[0]), Y(TOT_B), (XS[-1] - XS[0]) * KX_, (TOT_B - TT) * KY_, stroke=1, fill=0)
    for xv in XS[1:-1]:
        L(xv, TT, xv, HB, 1.0)
        if xv >= XS[5]:
            L(xv, HB, xv, TOT_B, 1.0)
    L(XS[0], HB, XS[-1], HB, 1.0)
    for i, h in enumerate(["S.No.", "BILTY NO.", "WEIGHT", "RATE", "AMOUNT", "HALTING", "Total"]):
        T((XS[i] + XS[i + 1]) / 2, 487, h, 11, "Helvetica-Bold", al="c")
    rows = [r for r in (b.get("rows") or []) if any(str(r.get(k, "") or "").strip() for k in ("lr_no", "amount", "halting", "descr", "weight"))]
    # har bilty: ek line numbers ki + descr ki lines (Ex. ... / Truck No ...)
    slots = []
    for i, r in enumerate(rows):
        slots.append(("row", i, r))
        dl = [x.strip() for x in str(r.get("descr", "") or "").split("\n") if x.strip()]
        if len(rows) > 3 and dl:     # zyada LR ho to description ek hi line mein, taaki A4 par fit rahe
            dl = ["  \u00b7  ".join(dl)]
        for ln in dl[:3]:
            slots.append(("descr", i, ln))
    nslot = max(len(slots), 8)
    rh = (TOT_T - HB) / nslot
    for k in range(nslot):   # descr wali line mein Weight/Rate/Amount ki khadi lakeer nahi (likhawat poori dikhe)
        descr_slot = k < len(slots) and slots[k][0] == "descr"
        for xv in XS[1:5]:
            if not (descr_slot and xv > XS[1]):
                L(xv, HB + k * rh, xv, HB + (k + 1) * rh, 1.0)
    for k in range(1, nslot):
        L(XS[0], HB + k * rh, XS[-1], HB + k * rh, 0.5)
    fs = 13 if rh >= 52 else 11.5 if rh >= 40 else 10.5 if rh >= 30 else 9.5
    for k, (kind, i, r) in enumerate(slots):
        ym = HB + k * rh + rh / 2 + fs * 0.75
        if kind == "row":
            T((XS[0] + XS[1]) / 2, ym, str(i + 1), fs, "Helvetica-Bold", INK_, "c")
            bno = " \u00b7 ".join(x for x in (str(r.get("lr_no", "") or "").strip(), fmt_ds(r.get("lr_date")) if r.get("lr_date") else "") if x)
            T(XS[1] + 12, ym, bno, fs, "Helvetica-Bold", INK_, maxw=XS[2] - XS[1] - 20)
            T((XS[2] + XS[3]) / 2, ym, r.get("weight", ""), fs, "Helvetica-Bold", INK_, "c", maxw=XS[3] - XS[2] - 12)
            T((XS[3] + XS[4]) / 2, ym, r.get("rate", ""), fs, "Helvetica-Bold", INK_, "c", maxw=XS[4] - XS[3] - 12)
            for col, v in ((4, num(r.get("amount"))), (5, num(r.get("halting"))), (6, brow_total(r))):
                if v:
                    T(XS[col + 1] - 14, ym, inr(v), fs, "Helvetica-Bold", INK_, "r", maxw=XS[col + 1] - XS[col] - 24)
        else:
            T((XS[1] + XS[5]) / 2, ym, r, fs, "Helvetica-Bold", INK_, "c", maxw=XS[5] - XS[1] - 30)
    L(XS[0], TOT_T, XS[-1], TOT_T, 1.0)
    T(60, TOT_T + 42, "TOTAL", 18, "Helvetica-Bold")
    tot_amt = sum(num(r.get("amount")) for r in rows); tot_h = sum(num(r.get("halting")) for r in rows); grand = tot_amt + tot_h
    if len(rows) > 1:
        T(XS[5] - 14, TOT_T + 42, inr(tot_amt) if tot_amt else "", 15, "Helvetica-Bold", INK_, "r", maxw=XS[5] - XS[4] - 24)
    T(XS[6] - 14, TOT_T + 42, inr(tot_h) if (tot_h and len(rows) > 1) else "", 15, "Helvetica-Bold", INK_, "r", maxw=XS[6] - XS[5] - 24)
    T(XS[7] - 14, TOT_T + 42, inr(grand) if grand else "", 20, "Helvetica-Bold", INK_, "r", maxw=XS[7] - XS[6] - 24)
    # AMT RECD
    T(XS[5] - 14, TOT_B + 44, "AMT. RECD.", 11, "Helvetica-Bold", al="r")
    c.setStrokeColorRGB(*BLUE); c.setLineWidth(1.0)
    c.rect(X(XS[5]), Y(TOT_B + 64), (XS[-1] - XS[5]) * KX_, 58 * KY_, stroke=1, fill=0)
    if num(b.get("amt_recd")):
        T(XS[-1] - 14, TOT_B + 44, inr(b.get("amt_recd")), 14, "Helvetica-Bold", INK_, "r")
    if str(b.get("remarks", "") or "").strip():   # AMT. RECD. ke baayen
        T(48, TOT_B + 44, "Remarks :", 11, "Helvetica-Bold")
        T(48 + W("Remarks :", "Helvetica-Bold", 11) + 10, TOT_B + 44, str(b["remarks"]).strip(), 11.5, "Helvetica-Bold", INK_,
          maxw=XS[5] - 230 - 48 - W("Remarks :", "Helvetica-Bold", 11))
    # Rupees in words
    T(48, 1108, "Rupees", 11, "Helvetica-Bold")
    dots(118, 1150, 1112)
    T(128, 1104, amount_words(grand) if grand else "", 13, "Helvetica-Bold", INK_, maxw=1015)
    # bank (sirf tab jab Company Details mein bhara ho)
    bank = ", ".join(x for x in (cfg("BANK_NAME"), cfg("BANK_BRANCH")) if x)
    acc = " ".join(x for x in ((f"A/c No. {cfg('BANK_AC')}" if cfg("BANK_AC") else ""), (f"IFSC : {cfg('BANK_IFSC')}" if cfg("BANK_IFSC") else "")) if x)
    acc = acc.replace(" IFSC", ", IFSC")
    if bank:
        T(48, 1146, "Our Bank : " + bank, 10, "Helvetica-Bold", maxw=700)
    if acc:
        T(48, 1170, acc, 10, "Helvetica-Bold", maxw=700)
    # QR (scan karne par yahi bill khulta hai)
    try:   # upar-daayen kone mein
        _draw_qr(c, bill_qr_payload(d, b), X(1440), 100 * KY_, 108 * KX_, PH_)
        T(1494, 232, "Scan to open bill", 7.5, "Helvetica-Bold", al="c")
    except Exception:
        pass
    # sign
    if b.get("sign", True) and os.path.exists(SEAL):
        c.drawImage(ImageReader(SEAL), X(1180), Y(1132), (1556 - 1180) * KX_, (1132 - 1050) * KY_,
                    preserveAspectRatio=True, anchor="e", mask="auto")
    elif b.get("sign", True) and os.path.exists(SIGN):
        c.drawImage(ImageReader(SIGN), X(1300), Y(1146), 240 * KX_, 62 * KY_, preserveAspectRatio=True, anchor="c", mask="auto")
    T(1550, 1166, "For, " + COMPANY.upper(), 12, "Times-Bold", BLUE, "r", maxw=500)
    c.showPage(); c.save()
    return buf.getvalue()

# ---- Bill ka QR: scan karne par yahi bill khulta hai (LR wale QR jaisa) ----
def bill_token(d, b, short=False):
    bb = {k: b.get(k, "") for k in ("inv_no", "inv_date", "buyer", "buyer_addr", "buyer_gstin", "amt_recd", "bill_to", "remarks")}
    bb["sign"] = 1 if b.get("sign", True) else 0
    bb["rows"] = [{k: (str(r.get(k, "") or "")[:60] if short and k == "descr" else r.get(k, ""))
                   for k in ("lr_no", "lr_date", "weight", "rate", "amount", "halting", "descr")} for r in (b.get("rows") or [])]
    if short:
        bb["buyer_addr"] = str(bb["buyer_addr"])[:50]
    raw = json.dumps([d.get("lr_no", ""), bb], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    comp = co.compress(raw) + co.flush()
    sig = hmac.new(_qr_secret() + b"/bill", comp, hashlib.sha256).digest()[:6]
    return base64.urlsafe_b64encode(sig + comp).decode().rstrip("=")

def bill_from_token(tok):
    raw = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    sig, comp = raw[:6], raw[6:]
    if not hmac.compare_digest(sig, hmac.new(_qr_secret() + b"/bill", comp, hashlib.sha256).digest()[:6]):
        raise ValueError("signature galat")
    lr_no, b = json.loads(zlib.decompressobj(-15).decompress(comp, 40000).decode("utf-8"))
    b["sign"] = bool(b.get("sign", 1))
    return {"lr_no": lr_no}, b

def bill_qr_payload(d, b):
    """APP_URL ho to bill kholne ka link, warna bill ki details ka text."""
    base = str(cfg("APP_URL")).strip().rstrip("/")
    if base:
        if not base.startswith("http"):
            base = "https://" + base
        url = base + "/?bill=" + bill_token(d, b)
        if len(url) > 480:   # QR chhota aur aasaani se scan hone layak rahe
            url = base + "/?bill=" + bill_token(d, b, short=True)
        return url
    rows = [("Bill No", b.get("inv_no")), ("Date", fmt_d(b.get("inv_date"))), ("M/s", b.get("buyer")),
            ("Bilty", ", ".join(bill_lrs(b))), ("Total", "Rs " + inr(bill_total(b))), ("From", cfg("COMPANY_NAME"))]
    return "\n".join(f"{k}: {v}" for k, v in rows if v)

def _draw_qr(c, text, x, ytop, size, H):
    """QR: x = baayan kinara (pt), ytop = upar se doori (pt), size = pt."""
    mat = qr_matrix(text); n = len(mat); cq = size / n
    c.setFillColorRGB(1, 1, 1); c.rect(x - 2, H - ytop - size - 2, size + 4, size + 4, stroke=0, fill=1)   # safed patti taaki scan ho
    c.setFillColorRGB(0, 0, 0)
    for r_, row_ in enumerate(mat):
        for k_, v_ in enumerate(row_):
            if v_:
                c.rect(x + k_ * cq, H - (ytop + (r_ + 1) * cq), cq + 0.1, cq + 0.1, stroke=0, fill=1)

def bill_pdf_name(d, b):
    s = re.sub(r"[^A-Za-z0-9 ._-]+", " ", f"Bill {b.get('inv_no', '')} {b.get('buyer', '')}" + (f" LR {d.get('lr_no', '')}" if lr_show(d.get("lr_no")) else ""))
    return re.sub(r"\s+", "_", s.strip())[:120] + ".pdf"

def save_bill(d, b, auto=False):
    """Bill ko pehli bilty (LR) ke saath save karta hai, aur party ka address yaad rakhta hai."""
    ss = st.session_state
    if not str(b.get("inv_no", "")).strip():
        ss["bmsg"] = ("error", "Bill No zaroori hai."); return False
    if not str(b.get("buyer", "")).strip():
        ss["bmsg"] = ("error", "M/s (party) ka naam zaroori hai."); return False
    used = bill_numbers(skip_lr=d["lr_no"])
    if _norm_no(b["inv_no"]) in used:
        ss["bmsg"] = ("error", f"Bill No {b['inv_no']} pehle se LR {used[_norm_no(b['inv_no'])]} ke bill mein hai. Bill save nahi hua.")
        return False
    try:
        nd = dict(d); nd["bill"] = b
        lr_save(nd)
        bill_party_save(b["buyer"], b.get("buyer_addr", ""), b.get("buyer_gstin", ""))
        ss["bmsg"] = ("success", f"Bill {b['inv_no']} " + ("(bina LR)" if is_nolr(d) else f"(LR {', '.join(bill_lrs(b)) or d['lr_no']})") + " save ho gaya.")
        if is_nolr(d):
            ss["_nolr_next"] = d["lr_no"]; ss.pop("b_nolr_new", None)   # agli baar yahi bill chuna rahe
        return True
    except Exception as e:
        ss["bmsg"] = ("error", f"Bill save nahi hua: {e}")
        return False

def bill_save_problem(d, b, rows=None):
    if not str(b.get("inv_no", "")).strip():
        return "Bill No bharein"
    if not str(b.get("buyer", "")).strip():
        return "Party ka naam (M/s) bharein"
    used = bill_numbers(skip_lr=d["lr_no"], rows=rows)
    if _norm_no(b["inv_no"]) in used:
        return f"Bill No {b['inv_no']} pehle se LR {used[_norm_no(b['inv_no'])]} ke bill mein hai - doosra number daalein"
    return ""

def bill_saved_same(d, b):
    try:
        old = dict((lr_get(d["lr_no"]) or {}).get("bill") or {})
        f = lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True, default=str)
        return bool(old) and f(old) == f(b)
    except Exception:
        return False

def bill_save_print_cb(d, b):
    if save_bill(d, b):
        st.session_state["autoprint"] = ("bill", str(b.get("inv_no", "")))

def open_bill_cb(lr_no):
    st.session_state["bill_lr"] = lr_no
    st.session_state["b_for"] = None
    st.session_state["page"] = "🧾 Bill"

def bill_from_form_cb(d):
    """Naya LR page se: LR save karke uska bill kholo."""
    ss = st.session_state
    if not (_norm_no(d.get("lr_no")) in lr_numbers() and _norm_no(ss.get("edit_lr")) == _norm_no(d.get("lr_no"))):
        if not save_current(d):
            return
    open_bill_cb(d["lr_no"])

def _fill_party():
    """Party ka naam badla to uska yaad rakha hua address/GSTIN bhar do."""
    ss = st.session_state
    _, p = party_find(ss.get("b_buyer", ""))
    if p:
        if p.get("name"):
            ss["b_buyer"] = p["name"]
        if p.get("addr"):
            ss["b_buyer_addr"] = p.get("addr", "")
        if p.get("gstin") or not str(ss.get("b_buyer_gstin", "")).strip():
            ss["b_buyer_gstin"] = p.get("gstin", "")

def _bill_to_cb(d):
    ss = st.session_state
    ch = ss.get("b_bill_to")
    if ch in ("Consignor", "Consignee"):
        who = ch.lower()
        ss["b_buyer"] = d.get(who, "")
        ss["b_buyer_addr"] = d.get("cnor_addr" if who == "consignor" else "cnee_addr", "")
        ss["b_buyer_gstin"] = d.get(who + "_gst", "")
        _fill_party()
    else:   # Third Party: naam khud likhein (naam likhte hi yaad rakha address aa jaata hai)
        ss["b_buyer"] = ""; ss["b_buyer_addr"] = ""; ss["b_buyer_gstin"] = ""

def _pick_bill_party_cb():
    ss = st.session_state
    nm = ss.get("b_pick_party")
    if nm and nm != "—":
        ss["b_buyer"] = nm; ss["b_buyer_addr"] = ""; ss["b_buyer_gstin"] = ""
        _fill_party()
    ss["b_pick_party"] = "—"

_RF = ("lr_no", "lr_date", "weight", "rate", "amount", "halting", "descr")

def _brow_rate_cb(i):
    """Bill line: Rate ya Weight badla to Amount = Weight x Rate ('2500/MT', '2.5/KG', 'Fixed 34000')."""
    ss = st.session_state
    rt = str(ss.get(f"b_r{i}_rate", "") or "")
    r, u = split_rate(rt)
    wt = str(ss.get(f"b_r{i}_weight", "") or "")
    if not u:
        u = "FIXED" if wt.strip().lower().startswith("fix") else (re.search(r"(MT|KG)", wt.upper()) or [None, "MT"])[1]
    a = rate_amount(wt, r, u)
    if a is not None and u != "FIXED":
        ss[f"b_r{i}_amount"] = f"{a:.2f}".rstrip("0").rstrip(".")

def _set_row(i, r):
    ss = st.session_state
    for k in _RF:
        ss[f"b_r{i}_{k}"] = str(r.get(k, "") or "")

def _get_rows():
    ss = st.session_state
    return [{k: str(ss.get(f"b_r{i}_{k}", "") or "").strip() if k != "descr" else str(ss.get(f"b_r{i}_{k}", "") or "")
             for k in _RF} for i in range(int(ss.get("b_n", 1)))]

def _load_bill_state(d):
    ss = st.session_state
    b = dict(bill_defaults(d)); b.update(d.get("bill") or {})
    for k in ("inv_no", "bill_to", "buyer", "buyer_addr", "buyer_gstin", "amt_recd", "remarks"):
        ss["b_" + k] = str(b.get(k, "") or "")
    try:
        ss["b_inv_date"] = dt.date.fromisoformat(str(b.get("inv_date")))
    except ValueError:
        ss["b_inv_date"] = dt.date.today()
    ss["b_sign"] = bool(b.get("sign", True))
    if ss["b_bill_to"] == "Doosri party":
        ss["b_bill_to"] = "Third Party"
    if ss["b_bill_to"] not in PAYERS:
        ss["b_bill_to"] = "Consignor"
    rows = b.get("rows") or [bill_row_from_lr(d)]
    ss["b_n"] = max(1, min(len(rows), MAX_BROWS))
    for i in range(MAX_BROWS):
        _set_row(i, rows[i] if i < len(rows) else {})
    if not d.get("bill"):   # naya bill: party master se address
        _fill_party()
        if not ss["b_buyer_gstin"]:
            ss["b_buyer_gstin"] = d.get("consignor_gst", "")
    ss["b_for"] = d["lr_no"]

def _pick_no(v, opts):
    """Dropdown ka value wapas LR/Bill number mein. Streamlit dikhne wali likhawat se pehchanta hai - likhawat badle
    (jaise bill save hone par '✅ Bill' juda) to poori line aa jaati hai; uska pehla hissa (' | ' se pehle) number hai."""
    if v in opts:
        return v
    head = _norm_no(str(v or "").split(" | ")[0])
    return next((o for o in opts if _norm_no(o) == head), None)

def _fix_pick(key, opts, multi=False, default=None):
    """Widget banne se pehle uski value saaf karo, taaki galat value se error na aaye."""
    ss = st.session_state
    if key not in ss:
        return
    if multi:
        vals = [_pick_no(v, opts) for v in (ss.get(key) or [])]
        ss[key] = list(dict.fromkeys(v for v in vals if v is not None))
    else:
        v = _pick_no(ss.get(key), opts)
        ss[key] = v if v is not None else (default if default is not None else (opts[0] if opts else None))

def lr_bill_map(rows):
    """Har LR kis bill mein hai: {LR no: (bill no, jis LR par bill saved hai)} - ek bill mein kai LR ho sakti hain."""
    out = {}
    for x in rows:
        b = x.get("bill") or {}
        if not b.get("inv_no"):
            continue
        for n in (bill_lrs(b) or [x["lr_no"]]):
            out[_norm_no(n)] = (b["inv_no"], x["lr_no"])
    return out

def _write_rows(rows):
    ss = st.session_state
    rows = rows[:MAX_BROWS] or [{}]
    for i in range(MAX_BROWS):
        _set_row(i, rows[i] if i < len(rows) else {})
    ss["b_n"] = len(rows)

def _sync_lrs(byno):
    ss = st.session_state
    have = {_norm_no(n): n for n in byno}
    ss["b_lrs"] = [have[_norm_no(r["lr_no"])] for r in _get_rows() if _norm_no(r["lr_no"]) in have]

def _lrs_cb(byno, primary):
    """Multiselect se LR chuni/hatayi -> bill ki lines usi hisaab se (badli hui lines waise hi rehti hain)."""
    ss = st.session_state
    sel = list(dict.fromkeys(x for x in (_pick_no(v, list(byno)) for v in (ss.get("b_lrs") or [])) if x))
    if primary not in sel:
        sel.insert(0, primary)
    cur = _get_rows()
    keep = {_norm_no(r["lr_no"]): r for r in cur if r["lr_no"]}
    known = {_norm_no(n) for n in byno}
    manual = [r for r in cur if _norm_no(r["lr_no"]) not in known and any(r.values())]
    _write_rows([keep.get(_norm_no(n)) or bill_row_from_lr(byno[n]) for n in sel] + manual)
    _sync_lrs(byno)

def _add_brow_cb(byno):
    """Khaali line - us LR ke liye jo software mein nahi hai."""
    ss = st.session_state
    n = int(ss.get("b_n", 1))
    if n < MAX_BROWS:
        _set_row(n, {}); ss["b_n"] = n + 1

def _del_brow_cb(byno):
    ss = st.session_state
    n = int(ss.get("b_n", 1))
    if n > 1:
        _set_row(n - 1, {}); ss["b_n"] = n - 1
        _sync_lrs(byno)

def _tp_pick_cb():
    """Teesri party: saved party chuni to naam/address/GSTIN bhar do."""
    ss = st.session_state
    if ss.get("b_tp_pick"):
        ss["b_buyer"] = ss["b_tp_pick"]; _fill_party()

def _pn_list():
    try:
        return sorted({(p.get("name") or "").strip() for p in bill_parties().values() if (p.get("name") or "").strip()}, key=str.upper)
    except Exception:
        return []

B_MODE_LR, B_MODE_NOLR = "🚚 LR se bill", "📝 Bina LR ka bill (sirf Invoice)"

def _nolr_new_cb():
    st.session_state["b_nolr_new"] = NOLR_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    st.session_state["b_nolr_pick"] = "__new__"; st.session_state["b_for"] = None

def _nolr_pick(nl):
    """Bina LR ka bill: naya ya pehle bana hua chunein."""
    ss = st.session_state
    opts = ["__new__"] + sorted(nl, key=lambda k: str((nl[k].get("bill") or {}).get("inv_date", "")), reverse=True)
    if ss.get("_nolr_next") in opts:   # abhi save hua bill hi chuna rahe
        ss["b_nolr_pick"] = ss.pop("_nolr_next")
    if ss.get("b_nolr_pick") not in opts:
        ss["b_nolr_pick"] = "__new__"
    if ss["b_nolr_pick"] == "__new__" and not ss.get("b_nolr_new"):
        ss["b_nolr_new"] = NOLR_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    def _lb(k):
        if k == "__new__":
            return "➕ Naya bill (bina LR)"
        b_ = nl[k].get("bill") or {}
        return f"{b_.get('inv_no', '')} | {b_.get('buyer', '')} | {b_.get('inv_date', '')}"
    c1, c2 = st.columns([3, 1])
    c1.selectbox("Kaunsa bill?", opts, key="b_nolr_pick", format_func=_lb)
    c2.button("➕ Naya", use_container_width=True, on_click=_nolr_new_cb, key="b_nolr_newbtn")
    k = ss["b_nolr_pick"]
    if k != "__new__":
        return nl[k]
    d = {kk: "" for kk in KEYS}
    d.update({"lr_no": ss["b_nolr_new"], "no_lr": True, "items": [], "date": str(dt.date.today()), "sign": True})
    return d

def bill_page():
    ss = st.session_state
    try:
        rows_all = lr_all(True)
    except Exception as e:
        st.error(f"Saved LR nahi mil paye: {e}"); return
    nl = {r["lr_no"]: r for r in rows_all if is_nolr(r)}
    if ss.get("bill_lr") in nl:   # Saved Bills se bina LR wala bill khola
        ss["b_mode"] = B_MODE_NOLR; ss["b_nolr_pick"] = ss["bill_lr"]; ss["bill_lr"] = None; ss["b_for"] = None
    st.radio("Bill kaise banayein?", [B_MODE_LR, B_MODE_NOLR], key="b_mode", horizontal=True,
             help="Kuch party ko LR nahi chahiye, sirf invoice - unke liye 'Bina LR ka bill' chunein.")
    nolr = ss.get("b_mode") == B_MODE_NOLR
    if nolr:
        rows = [_nolr_pick(nl)]; ss["b_pick"] = rows[0]["lr_no"]; ss["bill_lr"] = None
    else:
        rows = [r for r in rows_all if not is_nolr(r)]
    if not rows:
        st.info("Pehle LR save karein, phir uska bill yahan banega. Bina LR ka bill banana ho to upar '📝 Bina LR ka bill' chunein."); return
    nos = [r["lr_no"] for r in rows]
    want = ss.get("bill_lr")
    if want in nos:
        ss["b_pick"] = want; ss["bill_lr"] = None
    if ss.get("b_pick") not in nos:
        ss["b_pick"] = nos[0]
    byno = {r["lr_no"]: r for r in rows}
    bmap = lr_bill_map(rows)
    def _lab(n):   # likhawat badalni nahi chahiye (bill save hone par bhi) - warna dropdown ka chuna hua kho jaata hai
        x = byno.get(n) or {}
        return f"{n} | {x.get('consignor', '')} → {x.get('consignee', '')} | {x.get('frm', '')} → {x.get('to', '')}"
    _fix_pick("b_pick", nos)
    _fix_pick("b_lrs", nos, multi=True)
    if not nolr:
        st.selectbox("Kis LR (bilty) ka bill? (pehli LR)", nos, key="b_pick", format_func=_lab)
    d = byno[ss["b_pick"]]
    _billed = [f"{n} (Bill {bmap[_norm_no(n)][0]})" for n in nos[:40] if _norm_no(n) in bmap]
    if _billed:
        st.caption("✅ Bill ban chuka: " + ", ".join(_billed[:12]) + (" ..." if len(_billed) > 12 else ""))
    if ss.get("b_for") != d["lr_no"]:
        _load_bill_state(d)
        _sync_lrs(byno)
    inb = bmap.get(_norm_no(d["lr_no"]))
    if inb and _norm_no(inb[1]) != _norm_no(d["lr_no"]):
        st.info(f"Ye LR pehle se Bill {inb[0]} mein hai (wo bill LR {inb[1]} chun kar khulega).")
    if d.get("bill"):
        st.caption(f"Is LR ka bill {d['bill'].get('inv_no')} pehle se bana hai - badlaav karke dobara save/download kar sakte hain.")

    c1, c2 = st.columns(2)
    c1.text_input("Bill No.", key="b_inv_no")
    c2.date_input("Bill Date", key="b_inv_date", format="DD-MM-YYYY")
    used = bill_numbers(skip_lr=d["lr_no"], rows=rows)
    if _norm_no(ss["b_inv_no"]) in used:
        st.warning(f"⚠️ Bill No {ss['b_inv_no']} pehle se LR {used[_norm_no(ss['b_inv_no'])]} ke bill mein hai! Doosra number daalein.")

    st.markdown("**💰 Payment kaun karega?** (bill usi ke naam banega)")
    if nolr:
        ss["b_bill_to"] = "Third Party"
    else:
        st.radio("Payment kaun karega?", PAYERS, key="b_bill_to", horizontal=True,
                 format_func=lambda o: "Teesri party (naam likhein)" if o == "Third Party" else o,
                 on_change=_bill_to_cb, args=(d,), label_visibility="collapsed")
    third = ss["b_bill_to"] == "Third Party"
    st.text_input("Third Party ka naam (jiske naam bill banega)" if third else f"{ss['b_bill_to']} ka naam (M/s)",
                  key="b_buyer", on_change=_fill_party, placeholder="jaise Adarshini Enterprises" if third else "")
    if third and not str(ss.get("b_buyer", "")).strip():
        st.warning("Third Party ka naam likhein - bill isi naam se banega.")
    if third:
        ss.setdefault("b_pick_party", "—")
        st.selectbox("📇 Ya saved party chunein", ["—"] + party_names(), key="b_pick_party", on_change=_pick_bill_party_cb)
    g1, g2 = st.columns([2, 1])
    g1.text_input("Address / City (apne aap aata hai)", key="b_buyer_addr")
    g2.text_input("Party GSTIN (ho to)", key="b_buyer_gstin")

    st.markdown("**📑 Bill ki lines** (Bilty No khaali chhod sakte hain)" if nolr else "**📑 Is bill mein kaun kaun si LR?** (ek bill mein 1 se zyada LR - max " + str(MAX_BROWS) + ")")
    if not nolr:
        st.multiselect("Bill mein LR chunein", nos, key="b_lrs", format_func=_lab, max_selections=MAX_BROWS,
                       on_change=_lrs_cb, args=(byno, d["lr_no"]), label_visibility="collapsed",
                       placeholder="LR number chunein - jitni chahein")
    clash = [f"{n} (Bill {bmap[_norm_no(n)][0]})" for n in ss.get("b_lrs", [])
             if _norm_no(n) in bmap and _norm_no(bmap[_norm_no(n)][1]) != _norm_no(d["lr_no"])]
    if clash:
        st.warning("⚠️ Ye LR pehle se doosre bill mein hain: " + ", ".join(clash))
    st.markdown("**Bilty ki lines** (S.No · Bilty No · Weight · Rate · Amount · Halting) - zarurat ho to badal sakte hain")
    for i in range(int(ss.get("b_n", 1))):
        with st.container(border=True):
            a, b_, c_ = st.columns([1.2, 1.2, 1])
            a.text_input("Bilty No.", key=f"b_r{i}_lr_no")
            b_.text_input("Bilty Date (YYYY-MM-DD)", key=f"b_r{i}_lr_date")
            c_.text_input("Weight", key=f"b_r{i}_weight", on_change=_brow_rate_cb, args=(i,))
            e, f_, g_ = st.columns(3)
            e.text_input("Rate", key=f"b_r{i}_rate", placeholder="2500/MT, 2.5/KG ya Fixed", on_change=_brow_rate_cb, args=(i,),
                         help="Rate badalte hi Amount = Weight x Rate apne aap")
            f_.text_input("Amount Rs.", key=f"b_r{i}_amount")
            g_.text_input("Halting Rs.", key=f"b_r{i}_halting")
            st.text_area("Description (Ex. ... to ... / Truck No)", key=f"b_r{i}_descr", height=68)
    a1, a2 = st.columns(2)
    a1.button("➕ Khaali line (jo LR software mein nahi)", use_container_width=True, on_click=_add_brow_cb, args=(byno,),
              disabled=int(ss.get("b_n", 1)) >= MAX_BROWS)
    a2.button("➖ Aakhri line hatayein", use_container_width=True, on_click=_del_brow_cb, args=(byno,),
              disabled=int(ss.get("b_n", 1)) <= 1)
    st.text_input("AMT. RECD. (jitna paisa mila, khaali bhi chhod sakte hain)", key="b_amt_recd")
    st.text_input("Remarks (bill par chhapega, na ho to khaali)", key="b_remarks", max_chars=120)
    st.checkbox("✍️ Seal + signature lagayein", key="b_sign")

    b = {k: ss.get("b_" + k, "") for k in ("inv_no", "bill_to", "buyer", "buyer_addr", "buyer_gstin", "amt_recd", "remarks", "sign")}
    b["inv_no"] = str(b["inv_no"]).strip()
    b["inv_date"] = str(ss["b_inv_date"])
    b["rows"] = _get_rows()
    tot = bill_total(b)
    msg = f"**Bill Total: Rs {inr(tot)}**"
    if num(b.get("amt_recd")):
        msg += f"  |  Amt. Recd.: Rs {inr(b['amt_recd'])}  |  Baaki: Rs {inr(tot - num(b['amt_recd']))}"
    st.write(msg)

    pdf = make_bill_pdf(d, b)
    problem = bill_save_problem(d, b, rows)
    k1, k2 = st.columns([2, 1.4])
    if problem:   # save nahi ho sakta to PDF bhi nahi
        k1.button("💾 Save + 🧾 Bill PDF", use_container_width=True, type="primary", disabled=True, key="b_dl_off")
        k2.button("💾 Save + 🖨️ Print", use_container_width=True, disabled=True, key="b_pr_off")
        st.error("⚠️ " + problem)
    else:
        k1.button("💾 Save + 🧾 Bill PDF", use_container_width=True, type="primary", key='dfr2234', on_click=_defer_cb, args=('dfr2234',))
        _run_defer('dfr2234', save_bill, (d, b, True), dl=(pdf, bill_pdf_name(d, b)))
        k2.button("💾 Save + 🖨️ Print", use_container_width=True, on_click=bill_save_print_cb, args=(d, b))
        if bill_saved_same(d, b):
            ap = ss.pop("autoprint", None)
            print_button(pdf, "🖨️ Bill Print karein (saved ✅)", "pbill", auto=ap == ("bill", str(b.get("inv_no", ""))))
        else:
            st.caption("PDF ya Print ke liye upar ka button dabayein - bill pehle save hoga, phir PDF/Print.")
    if "bmsg" in ss:
        kind, txt = ss.pop("bmsg")
        _ = getattr(st, kind)(txt)
    with st.expander("👁️ Bill ka preview"):
        try:
            st.image(pdf_to_png(pdf), use_container_width=True)
        except Exception as e:
            st.caption(f"Preview nahi bana: {e}")



# ---------- LR REGISTER (form se entry + software ki LR -> professional Excel) ----------
REG_KEY = "__LR_REGISTER__"

def reg_manual():
    try:
        return json.loads(kv_get(REG_KEY) or "[]")
    except Exception:
        return []

def reg_manual_save(rows):
    kv_set(REG_KEY, json.dumps(rows, ensure_ascii=False))

def reg_rows(include_saved=True):
    """Register ki saari lines: haath se jodi hui + software mein bani LR (ek LR do baar nahi)."""
    out, seen = [], set()
    if include_saved:
        try:
            for x in lr_all():
                out.append({"date": str(x.get("date", "")), "lr_no": x["lr_no"], "consignor": x.get("consignor", ""),
                            "consignee": x.get("consignee", ""), "frm": x.get("frm", ""), "to": x.get("to", ""),
                            "truck": x.get("truck", ""), "src": "Software"})
                seen.add(_norm_no(x["lr_no"]))
        except Exception:
            pass
    for i, m in enumerate(reg_manual()):
        if _norm_no(m.get("lr_no")) in seen:
            continue
        out.append(dict(m, src="Form", idx=i)); seen.add(_norm_no(m.get("lr_no")))
    def k(r):
        try:
            return (dt.date.fromisoformat(r["date"]), r["lr_no"])
        except ValueError:
            return (dt.date.max, r["lr_no"])
    return sorted(out, key=k)

def _xl_wrap_row(ws, r, cols_widths, base=18):
    """Lambe naam (jaise ek se zyada Consignor) agli line mein aa jaayein: wrap + row ki oonchai badhao."""
    import textwrap
    from openpyxl.styles import Alignment
    lines = 1
    for col, w in cols_widths:
        c = ws.cell(r, col)
        txt = str(c.value or "")
        if not txt:
            continue
        c.alignment = Alignment(horizontal=c.alignment.horizontal, vertical="center", wrap_text=True, indent=c.alignment.indent)
        cpl = max(4, int(w * 1.05) - 2)   # Arial 10 mein lagbhag itne akshar ek line mein
        n = sum(max(1, len(textwrap.wrap(part, cpl))) for part in txt.split("\n"))
        lines = max(lines, n)
    ws.row_dimensions[r].height = max(base, 13.5 * lines + 4)

def reg_xlsx(rows, period=""):
    """LR Register ki professional Excel (company naam, address, GSTIN ke saath)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.worksheet.datavalidation import DataValidation
    ORANGE, BLUE, BAND = "E65100", "0D47A1", "F7F9FC"
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k)
    wb = Workbook(); ws = wb.active; ws.title = "LR Register"
    HEADS = ["SN", "Date", "LR Number", "Name of Consignor", "Name of Consignee", "From", "To", "Truck Number"]
    KEYS_ = [None, "date", "lr_no", "consignor", "consignee", "frm", "to", "truck"]
    COLS = "ABCDEFGH"; LC = COLS[len(HEADS) - 1]; CENTER = (1, 2, 3, 8)
    for col, w in zip(COLS, (6, 12, 12, 32, 32, 16, 16, 15)):
        ws.column_dimensions[col].width = w
    def band(row, text, size, color, bold=True, fill=None, h=None):
        ws.merge_cells(f"A{row}:{LC}{row}"); c = ws[f"A{row}"]; c.value = text
        c.font = F(size=size, bold=bold, color=color); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if fill:
            for col in COLS:
                ws[f"{col}{row}"].fill = PatternFill("solid", fgColor=fill)
        if h:
            ws.row_dimensions[row].height = h
    band(1, cfg("COMPANY_NAME", "Transport Company").upper(), 18, ORANGE, h=30)
    band(2, cfg("COMPANY_ADDRESS").replace("\n", ", "), 10, "333333", bold=False, h=16)
    info = [x for x in (f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "", f"Mob: {cfg('MOBILES')}" if cfg("MOBILES") else "", cfg("EMAIL")) if x]
    band(3, "     |     ".join(info), 9.5, "333333", bold=False, h=16)
    band(4, "LR REGISTER" + (f"   ({period})" if period else ""), 13, "FFFFFF", fill=BLUE, h=24)
    ws.row_dimensions[5].height = 6
    HDR, FIRST = 6, 7
    for i, h in enumerate(HEADS):
        c = ws.cell(HDR, i + 1, h)
        c.font = F(size=10.5, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor=ORANGE)
        c.alignment = Alignment(horizontal="center", vertical="center"); c.border = box
    ws.row_dimensions[HDR].height = 22
    extra = 50   # aage haath se likhne ke liye khaali lines
    LAST = FIRST + len(rows) + extra - 1
    for n in range(len(rows) + extra):
        r = FIRST + n
        if n < len(rows):
            x = rows[n]
            ws.cell(r, 1, n + 1)
            try:
                ws.cell(r, 2, dt.date.fromisoformat(str(x.get("date"))))
            except ValueError:
                ws.cell(r, 2, str(x.get("date") or ""))
            for col in range(3, len(HEADS) + 1):
                ws.cell(r, col, str(x.get(KEYS_[col - 1]) or ""))
        else:
            ws.cell(r, 1, f'=IF(C{r}="","",MAX($A${FIRST}:A{r - 1})+1)')
        for col in range(1, len(HEADS) + 1):
            c = ws.cell(r, col); c.border = box; c.font = F(size=10)
            c.alignment = Alignment(horizontal="center" if col in CENTER else "left", vertical="center", indent=0 if col in CENTER else 1)
            if n % 2:
                c.fill = PatternFill("solid", fgColor=BAND)
            if col >= 3:
                c.number_format = "@"
        ws.cell(r, 2).number_format = "dd-mm-yyyy"
        ws.row_dimensions[r].height = 18
        if n < len(rows):
            _xl_wrap_row(ws, r, [(4, 32), (5, 32), (6, 16), (7, 16), (8, 15)])
    dv = DataValidation(type="date", operator="greaterThan", formula1="DATE(2000,1,1)", allow_blank=True, showErrorMessage=True,
                        errorTitle="Date galat hai", error="Date dd-mm-yyyy mein likhein, jaise 10-12-2026")
    ws.add_data_validation(dv); dv.add(f"B{FIRST}:B{LAST}")
    ws.freeze_panes = f"A{FIRST}"; ws.auto_filter.ref = f"A{HDR}:{LC}{LAST}"
    ws.print_title_rows = f"{HDR}:{HDR}"; ws.print_area = f"A1:{LC}{LAST}"
    ws.page_setup.orientation = "landscape"; ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0; ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4; ws.page_margins.top = 0.5; ws.page_margins.bottom = 0.6
    ws.oddFooter.center.text = "Page &P of &N"; ws.oddFooter.right.text = cfg("COMPANY_NAME"); ws.oddFooter.right.size = 8
    ws.sheet_view.showGridLines = False
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def _reg_add_cb():
    ss = st.session_state
    no = str(ss.get("rg_lr", "")).strip()
    if not no:
        ss["rgmsg"] = ("error", "LR Number zaroori hai."); return
    if not (str(ss.get("rg_cnor", "")).strip() or str(ss.get("rg_cnee", "")).strip()):
        ss["rgmsg"] = ("error", "Consignor ya Consignee ka naam daalein."); return
    if any(_norm_no(r["lr_no"]) == _norm_no(no) and (ss.get("rg_edit") is None or r.get("idx") != ss["rg_edit"]) for r in reg_rows(True)):
        ss["rgmsg"] = ("error", f"LR {no} pehle se register mein hai. Dobara nahi joda."); return
    rows = reg_manual()
    _reg_put(rows, {"date": str(ss["rg_date"]), "lr_no": no, "consignor": str(ss.get("rg_cnor", "")).strip(),
                 "consignee": str(ss.get("rg_cnee", "")).strip(), "frm": str(ss.get("rg_frm", "")).strip(),
                 "to": str(ss.get("rg_place_to", "")).strip(), "truck": str(ss.get("rg_truck", "")).strip().upper()})
    try:
        reg_manual_save(rows)
        ss["rgmsg"] = ("success", f"LR {no} " + ("badal di gayi." if ss.get("rg_edit") is not None else "register mein jud gayi."))
        ss["rg_edit"] = None
        for k in ("rg_lr", "rg_cnor", "rg_cnee", "rg_frm", "rg_place_to", "rg_truck"):
            ss[k] = ""
    except Exception as e:
        ss["rgmsg"] = ("error", f"Save nahi hua: {e}")


def register_page():
    ss = st.session_state
    st.subheader("📒 LR Register")
    st.caption("Software mein bani LR apne aap register mein aati hain. Bahar (haath se) bani LR neeche form se jodein.")
    ss.setdefault("rg_date", dt.date.today())
    with st.form("rg_form"):
        a, b = st.columns(2)
        a.date_input("Date", key="rg_date", format="DD-MM-YYYY")
        b.text_input("LR Number", key="rg_lr")
        a.text_input("Name of Consignor", key="rg_cnor")
        b.text_input("Name of Consignee", key="rg_cnee")
        a.text_input("From", key="rg_frm")
        b.text_input("To", key="rg_place_to")
        a.text_input("Truck Number", key="rg_truck")
        st.form_submit_button("💾 Badlav save karein" if ss.get("rg_edit") is not None else "➕ Register mein jodein", type="primary", use_container_width=True, on_click=_reg_add_cb)
    if "rgmsg" in ss:
        kind, txt = ss.pop("rgmsg"); _ = getattr(st, kind)(txt)

    rows_all = reg_rows(st.checkbox("Software mein bani LR bhi register mein dikhayein", value=True, key="rg_inc"))
    dates = []
    for r in rows_all:
        try:
            dates.append(dt.date.fromisoformat(r["date"]))
        except ValueError:
            pass
    f1, f2 = st.columns(2)
    d_from = f1.date_input("Kab se", value=min(dates) if dates else dt.date.today(), format="DD-MM-YYYY", key="rg_from")
    d_to = f2.date_input("Kab tak", value=max(dates + [dt.date.today()]), format="DD-MM-YYYY", key="rg_to")
    def inrange(r):
        try:
            return d_from <= dt.date.fromisoformat(r["date"]) <= d_to
        except ValueError:
            return True
    rows = [r for r in rows_all if inrange(r)]
    st.write(f"**{len(rows)} LR**  ({d_from.strftime('%d-%m-%Y')} se {d_to.strftime('%d-%m-%Y')})")
    if rows:
        import pandas as pd
        pick_table(pd.DataFrame([{"SN": i + 1, "Date": fmt_d(r["date"]), "LR Number": r["lr_no"], "Name of Consignor": r["consignor"],
                                    "Name of Consignee": r["consignee"], "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Truck Number": r["truck"], "Kahan se": r["src"]}
                                   for i, r in enumerate(rows)]), A_regs(rows), "tb1")
        st.caption(CLICK)
    period = f"{d_from.strftime('%d-%m-%Y')} to {d_to.strftime('%d-%m-%Y')}" if rows else ""
    st.download_button("📥 Excel Register download karein", reg_xlsx(rows, period),
                       file_name=f"LR_Register_{d_from.strftime('%d-%m-%Y')}_to_{d_to.strftime('%d-%m-%Y')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       type="primary", use_container_width=True)
    rk_reg_pdf(rows, period)

def _bill_table(df, acts):
    """List: line par click karke bill chunein; aakhri mein Edit / Delete."""
    st.caption("👇 List mein kisi bhi bill ki line par click karein, neeche uske Edit / PDF / Print button aa jayenge.")
    return sel_table(df, acts, "sb_table")


def _bill_pick_ui(shown, sel):
    """List click ya Bill number se ek bill chunein; kuch na chuna ho to None."""
    _click_wins(sel, "sb_jump", "_sb_last")
    j1, _j2 = st.columns([3, 1])
    jn = j1.text_input("Ya Bill number likhein", key="sb_jump", placeholder="Bill number").strip().upper()
    if jn:
        hit = [i for i, r in enumerate(shown) if str((r.get("bill") or {}).get("inv_no", "")).strip().upper() == jn]
        if not hit:
            j1.caption("Ye Bill number list mein nahi mila.")
            return None
        pick = hit[0]
    elif sel and sel[0] < len(shown):
        pick = sel[0]
    else:
        st.info("Upar list mein bill par click karein (ya Bill number likhein).")
        return None
    r_ = shown[pick]; b_ = r_.get("bill") or {}
    st.markdown(f"**Chuna gaya Bill: {b_.get('inv_no', '')}** | {b_.get('buyer', '')} | LR {r_.get('lr_no', '')}")
    return pick


def saved_bills_page():
    ss = st.session_state
    st.subheader("🗂️ Saved Bills")
    try:
        rows = [r for r in lr_all(True) if (r.get("bill") or {}).get("inv_no")]
    except Exception as e:
        st.error(f"Bills nahi mil paye: {e}"); return
    if not rows:
        st.info("Abhi koi bill save nahi hua. LR ka bill '🧾 Bill' section se banayein."); return
    def bdate(r):
        try:
            return dt.date.fromisoformat(str(r["bill"].get("inv_date")))
        except ValueError:
            return None
    q = st.text_input("🔍 Dhoondhein (Bill No / Party / Bilty No / Truck)", key="sb_q").strip().lower()
    ds = [x for x in (bdate(r) for r in rows) if x]
    f1, f2 = st.columns(2)
    d_from = f1.date_input("Kab se", value=min(ds) if ds else dt.date.today(), format="DD-MM-YYYY", key="sb_from")
    d_to = f2.date_input("Kab tak", value=max(ds + [dt.date.today()]), format="DD-MM-YYYY", key="sb_to")
    def keep(r):
        b = r["bill"]; dd = bdate(r)
        if dd and not (d_from <= dd <= d_to):
            return False
        hay = " ".join(str(x) for x in [b.get("inv_no"), b.get("buyer"), b.get("buyer_gstin"), r["lr_no"], r.get("truck")]
                       + bill_lrs(b) + [x.get("descr", "") for x in (b.get("rows") or [])]).lower()
        return q in hay if q else True
    shown = sorted([r for r in rows if keep(r)], key=lambda r: (bdate(r) or dt.date.min, str(r["bill"].get("inv_no"))), reverse=True)
    tot_g = tot_r = 0.0
    table = []
    for r in shown:
        b = r["bill"]; grand = bill_total(b); rec = num(b.get("amt_recd"))
        tot_g += grand; tot_r += rec
        table.append({"Bill No": b.get("inv_no"), "Date": fmt_d(b.get("inv_date")), "Bilty No": ", ".join(bill_lrs(b)) or r["lr_no"],
                      "M/s (Party)": b.get("buyer"), "Payment By": str(b.get("bill_to") or "").replace("Doosri party", "Third Party"),
                      "Bill Total": inr(grand), "Amt. Recd.": inr(rec) if rec else "",
                      "Baaki": inr(grand - rec)})
    st.write(f"**{len(shown)} bill**  |  Bill Total: Rs {inr(tot_g)}  |  Mila: Rs {inr(tot_r)}  |  Baaki: Rs {inr(tot_g - tot_r)}")
    if not shown:
        st.info("In filters mein koi bill nahi mila."); return
    import pandas as pd
    _sel = _bill_table(pd.DataFrame(table), [A_bill(r) for r in shown])
    idx = _bill_pick_ui(shown, _sel)
    if idx is None:
        return
    r = shown[idx]; b = r["bill"]
    try:
        pdf = make_bill_pdf(r, b)
    except Exception as e:
        st.error(f"Bill PDF nahi bani: {e}"); return
    c1, c2 = st.columns(2)
    c1.button("✏️ Bill kholein / badlein", type="primary", use_container_width=True, on_click=open_bill_cb, args=(r["lr_no"],))
    c2.download_button("📄 Bill PDF download", pdf, file_name=bill_pdf_name(r, b), mime="application/pdf", use_container_width=True)
    delete_ui("bill", r["lr_no"], f"Bill {b.get('inv_no', '')}", "Sirf bill hatega, LR saved rahenge.")
    p1, p2 = st.columns(2)
    with p1:
        print_button(pdf, f"🖨️ Bill {b.get('inv_no', '')} Print", "sbp")
    with p2:
        try:
            print_button(make_pdf(r), f"🖨️ LR {r['lr_no']} Print", "sbl")
        except Exception:
            pass
    with st.expander("👁️ Bill ka preview"):
        try:
            st.image(pdf_to_png(pdf), use_container_width=True)
        except Exception as e:
            st.caption(f"Preview nahi bana: {e}")

# ---------- REPORTS: din-wise / mahine-wise LR report (screen + Excel) ----------
def _lr_date(r):
    try:
        return dt.date.fromisoformat(str(r.get("date")))
    except ValueError:
        return None

def report_data(d_from, d_to):
    rows = []
    for r in lr_all():
        dd = _lr_date(r)
        if dd and d_from <= dd <= d_to:
            rows.append(r)
    return sorted(rows, key=lambda r: (_lr_date(r), str(r["lr_no"])))

def _months(d_from, d_to):
    out, y, m = [], d_from.year, d_from.month
    while (y, m) <= (d_to.year, d_to.month):
        out.append(dt.date(y, m, 1)); m += 1
        if m == 13:
            y, m = y + 1, 1
    return out

def report_xlsx(rows, d_from, d_to):
    """3 sheet: Day-wise, Month-wise (dono formulas se LR Details par), aur LR Details."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    ORANGE, BLUE, BAND, TOT = "E65100", "0D47A1", "F7F9FC", "FFF3E0"
    thin = Side(style="thin", color="9E9E9E"); box = Border(left=thin, right=thin, top=thin, bottom=thin)
    F = lambda **k: Font(name="Arial", **k)
    MONEY = '#,##0.00;-#,##0.00;"-"'; CNT = '0;-0;"-"'
    period = f"{d_from.strftime('%d-%m-%Y')} to {d_to.strftime('%d-%m-%Y')}"
    wb = Workbook()

    def header(ws, title, ncol, widths):
        cols = [chr(65 + i) for i in range(ncol)]; lc = cols[-1]
        for col, w in zip(cols, widths):
            ws.column_dimensions[col].width = w
        def band(row, text, size, color, bold=True, fill=None, h=None):
            ws.merge_cells(f"A{row}:{lc}{row}"); c = ws[f"A{row}"]; c.value = text
            c.font = F(size=size, bold=bold, color=color); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            if fill:
                for col in cols:
                    ws[f"{col}{row}"].fill = PatternFill("solid", fgColor=fill)
            if h:
                ws.row_dimensions[row].height = h
        band(1, cfg("COMPANY_NAME", "Transport Company").upper(), 16, ORANGE, h=26)
        band(2, cfg("COMPANY_ADDRESS").replace("\n", ", "), 9.5, "333333", bold=False, h=15)
        info = [x for x in (f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "", f"Mob: {cfg('MOBILES')}" if cfg("MOBILES") else "") if x]
        band(3, "     |     ".join(info), 9, "333333", bold=False, h=15)
        band(4, f"{title}   ({period})", 12.5, "FFFFFF", fill=BLUE, h=22)
        ws.row_dimensions[5].height = 6
        ws.sheet_view.showGridLines = False
        ws.page_setup.paperSize = ws.PAPERSIZE_A4; ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_options.horizontalCentered = True
        ws.page_margins.left = ws.page_margins.right = 0.4
        ws.oddFooter.center.text = "Page &P of &N"; ws.oddFooter.right.text = cfg("COMPANY_NAME"); ws.oddFooter.right.size = 8
        return cols

    def head_row(ws, heads, r=6):
        for i, h in enumerate(heads):
            c = ws.cell(r, i + 1, h); c.font = F(size=10, bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=ORANGE); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = box
        ws.row_dimensions[r].height = 30

    def style_row(ws, r, n, ncol, center=(), fmt=None, total=False):
        for col in range(1, ncol + 1):
            c = ws.cell(r, col); c.border = box; c.font = F(size=10, bold=total)
            c.alignment = Alignment(horizontal="center" if col in center else ("right" if fmt and col in fmt else "left"), vertical="center", indent=0 if (col in center or (fmt and col in fmt)) else 1)
            if total:
                c.fill = PatternFill("solid", fgColor=TOT)
            elif n % 2:
                c.fill = PatternFill("solid", fgColor=BAND)
            if fmt and col in fmt:
                c.number_format = fmt[col]

    # ---- LR Details (pehle bana lete hain, baaki sheet isse formulas lete hain) ----
    det = wb.active; det.title = "LR Details"
    wd = header(det, "LR DETAILS", 13, (6, 11, 11, 26, 26, 13, 13, 13, 11, 10, 13, 13, 13))
    head_row(det, ["SN", "Date", "LR Number", "Consignor", "Consignee", "From", "To", "Truck No.", "Weight", "Freight Type",
                   "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    FIRST = 7
    for n, r in enumerate(rows):
        i = FIRST + n
        vals = [n + 1, _lr_date(r), str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""),
                r.get("truck", ""), wtxt(r), r.get("ftype", ""), lr_total(r), num(r.get("advance"))]
        for col, v in enumerate(vals, 1):
            det.cell(i, col, v)
        det.cell(i, 13, f"=K{i}-L{i}")
        style_row(det, i, n, 13, center=(1, 2, 3, 8, 10), fmt={11: MONEY, 12: MONEY, 13: MONEY})
        det.cell(i, 2).number_format = "dd-mm-yyyy"
        _xl_wrap_row(det, i, [(4, 26), (5, 26), (6, 13), (7, 13), (8, 13), (9, 11)])
    last = FIRST + max(len(rows), 1) - 1
    tr = last + 1
    det.cell(tr, 1, "Total"); det.merge_cells(f"A{tr}:J{tr}")
    for col, L in ((11, "K"), (12, "L"), (13, "M")):
        det.cell(tr, col, f"=SUM({L}{FIRST}:{L}{last})")
    style_row(det, tr, 0, 13, center=(1,), fmt={11: MONEY, 12: MONEY, 13: MONEY}, total=True)
    det.freeze_panes = f"A{FIRST}"; det.auto_filter.ref = f"A6:M{last}"; det.print_title_rows = "6:6"
    det.page_setup.orientation = "landscape"
    RNG = lambda col: f"'LR Details'!${col}${FIRST}:${col}${last}"

    # ---- Day-wise ----
    dw = wb.create_sheet("Day-wise", 0)
    header(dw, "DAY-WISE LR REPORT", 7, (6, 13, 12, 10, 16, 16, 16))
    head_row(dw, ["SN", "Date", "Day", "No. of LR", "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    days = [d_from + dt.timedelta(days=k) for k in range((d_to - d_from).days + 1)]
    for n, day in enumerate(days):
        i = FIRST + n
        dw.cell(i, 1, n + 1); dw.cell(i, 2, day); dw.cell(i, 3, day.strftime("%A"))
        dw.cell(i, 4, f"=COUNTIFS({RNG('B')},B{i})")
        dw.cell(i, 5, f"=SUMIFS({RNG('K')},{RNG('B')},B{i})")
        dw.cell(i, 6, f"=SUMIFS({RNG('L')},{RNG('B')},B{i})")
        dw.cell(i, 7, f"=E{i}-F{i}")
        style_row(dw, i, n, 7, center=(1, 2, 3, 4), fmt={4: CNT, 5: MONEY, 6: MONEY, 7: MONEY})
        dw.cell(i, 2).number_format = "dd-mm-yyyy"
    dl = FIRST + len(days) - 1; t = dl + 1
    dw.cell(t, 1, "Total"); dw.merge_cells(f"A{t}:C{t}")
    for col, L in ((4, "D"), (5, "E"), (6, "F"), (7, "G")):
        dw.cell(t, col, f"=SUM({L}{FIRST}:{L}{dl})")
    style_row(dw, t, 0, 7, center=(1, 4), fmt={4: CNT, 5: MONEY, 6: MONEY, 7: MONEY}, total=True)
    dw.freeze_panes = f"A{FIRST}"; dw.print_title_rows = "6:6"; dw.page_setup.orientation = "portrait"

    # ---- Month-wise ----
    mw = wb.create_sheet("Month-wise", 1)
    header(mw, "MONTH-WISE LR REPORT", 6, (6, 16, 10, 17, 17, 17))
    head_row(mw, ["SN", "Month", "No. of LR", "Total Freight (Rs)", "Advance (Rs)", "Balance (Rs)"])
    months = _months(d_from, d_to)
    for n, m1 in enumerate(months):
        i = FIRST + n
        nxt = dt.date(m1.year + (m1.month == 12), m1.month % 12 + 1, 1)
        lo, hi = max(m1, d_from), min(nxt - dt.timedelta(days=1), d_to)
        mw.cell(i, 1, n + 1); mw.cell(i, 2, m1.strftime("%B %Y"))
        cond = f'{RNG("B")},">="&DATE({lo.year},{lo.month},{lo.day}),{RNG("B")},"<="&DATE({hi.year},{hi.month},{hi.day})'
        mw.cell(i, 3, f"=COUNTIFS({cond})")
        mw.cell(i, 4, f"=SUMIFS({RNG('K')},{cond})")
        mw.cell(i, 5, f"=SUMIFS({RNG('L')},{cond})")
        mw.cell(i, 6, f"=D{i}-E{i}")
        style_row(mw, i, n, 6, center=(1, 2, 3), fmt={3: CNT, 4: MONEY, 5: MONEY, 6: MONEY})
    ml = FIRST + len(months) - 1; t = ml + 1
    mw.cell(t, 1, "Total"); mw.merge_cells(f"A{t}:B{t}")
    for col, L in ((3, "C"), (4, "D"), (5, "E"), (6, "F")):
        mw.cell(t, col, f"=SUM({L}{FIRST}:{L}{ml})")
    style_row(mw, t, 0, 6, center=(1, 3), fmt={3: CNT, 4: MONEY, 5: MONEY, 6: MONEY}, total=True)
    mw.freeze_panes = f"A{FIRST}"; mw.page_setup.orientation = "portrait"
    wb.active = 0
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def reports_page():
    import pandas as pd
    st.subheader("📊 LR Reports")
    today = dt.date.today()
    fy0 = today.year if today.month >= 4 else today.year - 1
    mode = st.radio("Kis samay ki report?", ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"], horizontal=True, key="rp_mode")
    if mode == "Is mahina":
        d_from, d_to = today.replace(day=1), today
    elif mode == "Mahina chunein":
        opts = []
        y, m = today.year, today.month
        for _ in range(24):
            opts.append(dt.date(y, m, 1)); m -= 1
            if m == 0:
                y, m = y - 1, 12
        m1 = st.selectbox("Mahina", opts, format_func=lambda x: x.strftime("%B %Y"), key="rp_month")
        nxt = dt.date(m1.year + (m1.month == 12), m1.month % 12 + 1, 1)
        d_from, d_to = m1, min(nxt - dt.timedelta(days=1), today) if m1 <= today else nxt - dt.timedelta(days=1)
    elif mode == "Financial year":
        fy = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]} (Apr {y} - Mar {y + 1})", key="rp_fy")
        d_from, d_to = dt.date(fy, 4, 1), min(dt.date(fy + 1, 3, 31), today)
    else:
        c1, c2 = st.columns(2)
        d_from = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key="rp_from")
        d_to = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key="rp_to")
        if d_to < d_from:
            st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return
    try:
        rows = report_data(d_from, d_to)
    except Exception as e:
        st.error(f"LR nahi mil paye: {e}"); return
    fr = sum(lr_total(r) for r in rows); adv = sum(num(r.get("advance")) for r in rows)
    st.caption(f"{d_from.strftime('%d-%m-%Y')} se {d_to.strftime('%d-%m-%Y')}")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Kul LR", len(rows)); k2.metric("Freight", f"₹ {inr(fr)}"); k3.metric("Advance", f"₹ {inr(adv)}"); k4.metric("Balance", f"₹ {inr(fr - adv)}")
    if not rows:
        st.info("Is samay mein koi LR nahi bani.")
    t1, t2, t3 = st.tabs(["📅 Day-wise", "🗓️ Month-wise", "📄 LR list"])
    with t1:
        by = {}
        for r in rows:
            g = by.setdefault(_lr_date(r), [0, 0.0, 0.0]); g[0] += 1; g[1] += lr_total(r); g[2] += num(r.get("advance"))
        st.dataframe(pd.DataFrame([{"Date": dd.strftime("%d-%m-%Y"), "Day": dd.strftime("%A"), "No. of LR": v[0],
                                    "Freight": inr(v[1]), "Advance": inr(v[2]), "Balance": inr(v[1] - v[2])}
                                   for dd, v in sorted(by.items())]), hide_index=True, use_container_width=True)
        st.caption("Screen par sirf LR wale din. Excel mein poore samay ka har din aata hai.")
    with t2:
        bm = {}
        for r in rows:
            k = _lr_date(r).replace(day=1); g = bm.setdefault(k, [0, 0.0, 0.0]); g[0] += 1; g[1] += lr_total(r); g[2] += num(r.get("advance"))
        st.dataframe(pd.DataFrame([{"Month": k.strftime("%B %Y"), "No. of LR": v[0], "Freight": inr(v[1]), "Advance": inr(v[2]),
                                    "Balance": inr(v[1] - v[2])} for k, v in sorted(bm.items())]), hide_index=True, use_container_width=True)
    with t3:
        pick_table(pd.DataFrame([{"Date": _lr_date(r).strftime("%d-%m-%Y"), "LR No": r["lr_no"], "Consignor": r.get("consignor", ""),
                                    "Consignee": r.get("consignee", ""), "From": r.get("frm", ""), "To": r.get("to", ""),
                                    "Truck": r.get("truck", ""), "Freight": inr(lr_total(r))} for r in rows]), [A_lr(r) for r in rows], "tb2")
        st.caption(CLICK)
    st.download_button("📥 Excel Report download karein (Day-wise + Month-wise + LR Details)", report_xlsx(rows, d_from, d_to),
                       file_name=f"LR_Report_{d_from.strftime('%d-%m-%Y')}_to_{d_to.strftime('%d-%m-%Y')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", type="primary", use_container_width=True)
    rk_lr_pdf(rows, d_from, d_to)

# ---------- Password (login ID nahi, sirf password) ----------
import secrets as _secrets

def _pw_hash(pw, salt=None):
    salt = salt or _secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return f"{salt}${h}"

def _pw_ok(pw, stored):
    try:
        salt, h = stored.split("$", 1)
        return hmac.compare_digest(_pw_hash(pw, salt).split("$", 1)[1], h)
    except Exception:
        return False

def pw_get():
    """Saved password ka hash ('' = abhi password nahi bana). Online ho to Supabase, warna lr.db."""
    sb = _sb()
    if sb:
        import requests
        r = requests.get(sb[0] + "/rest/v1/" + SB_TABLE + f"?select=data&lr_no=eq.{PW_ROW}", headers=sb[1], timeout=20)
        _chk(r)
        rows = r.json()
        return rows[0]["data"] if rows else ""
    with db() as c:
        r = c.execute("select v from settings where k='APP_PASSWORD_HASH'").fetchone()
    return r[0] if r and r[0] else ""

def pw_set(pw):
    hv = _pw_hash(pw)
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        r = requests.post(sb[0] + "/rest/v1/" + SB_TABLE + "?on_conflict=lr_no", headers=h, timeout=20,
                          json={"lr_no": PW_ROW, "data": hv, "updated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z"})
        _chk(r)
        return
    with db() as c:
        c.execute("insert or replace into settings values('APP_PASSWORD_HASH', ?)", (hv,))

def pw_check(pw, stored):
    """Saved password, ya secrets ka MASTER_PASSWORD (password bhool jaane par)."""
    master = str(S.get("MASTER_PASSWORD", "")).strip()
    return bool(pw) and ((stored and _pw_ok(pw, stored)) or (master and hmac.compare_digest(pw, master)))

def _login_header(name, emoji="🚚", logo_file="logo.png"):
    """Login page par beech mein company ka logo aur naam (logo na ho to purana title)."""
    import base64, html as _h
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), logo_file)
    if os.path.exists(p):
        try:
            b64 = base64.b64encode(open(p, "rb").read()).decode()
            st.markdown(
                f'<div style="text-align:center;margin:6px 0 2px"><img src="data:image/png;base64,{b64}" '
                f'style="max-height:140px;max-width:85%;object-fit:contain"></div>'
                f'<h2 style="text-align:center;margin:4px 0 10px">{_h.escape(str(name))}</h2>', unsafe_allow_html=True)
            return
        except Exception:
            pass
    st.title(f"{emoji} {name}")


def login_gate():
    ss = st.session_state
    if ss.get("auth"):
        return
    try:
        stored = pw_get()
    except Exception as e:
        st.error(f"Password check nahi ho paya: {e}")
        st.stop()
    _login_header((cfg("COMPANY_NAME") or "SN Voice LR"), "🚚")
    if not stored:
        st.subheader("🔐 Naya password banayein")
        st.caption("Pehli baar: app ke liye password rakhein. Aage se app kholne par sirf yahi password daalna hoga.")
        with st.form("pw_new"):
            p1 = st.text_input("Naya password", type="password")
            p2 = st.text_input("Password dobara", type="password")
            if st.form_submit_button("✅ Password set karein", type="primary", use_container_width=True):
                if len(p1) < 4:
                    st.error("Password kam se kam 4 akshar ka rakhein.")
                elif p1 != p2:
                    st.error("Dono password ek jaise nahi hain.")
                else:
                    try:
                        pw_set(p1); ss["auth"] = True; st.rerun()
                    except Exception as e:
                        st.error(f"Password save nahi hua: {e}")
    else:
        st.subheader("🔐 Password daalein")
        with st.form("pw_login"):
            p = st.text_input("Password", type="password")
            if st.form_submit_button("🔓 Kholein", type="primary", use_container_width=True):
                if pw_check(p, stored):
                    ss["auth"] = True; st.rerun()
                else:
                    st.error("Password galat hai.")
    st.stop()

# ---------- Bill QR viewer: QR scan karne par bill khulta hai ----------
if "bill" in st.query_params and str(S.get("BILL_ENABLED", "true")).strip().lower() not in ("false", "0", "no", "off"):
    try:
        _d, _b = bill_from_token(str(st.query_params["bill"]))
        st.title("🧾 " + (cfg("COMPANY_NAME") or "Invoice"))
        st.subheader(f"Bill No: {_b['inv_no']}  |  LR: {_d['lr_no']}")
        _pdf = make_bill_pdf(_d, _b)
        _png = pdf_to_png(_pdf)
        if _png:
            st.image(_png, use_container_width=True)
        st.download_button("📄 Bill PDF download karein", _pdf, file_name=bill_pdf_name(_d, _b), mime="application/pdf",
                           use_container_width=True, type="primary")
    except Exception:
        st.error("Ye bill link sahi nahi hai ya badal diya gaya hai. Nayi QR scan karein.")
    st.stop()

# ---------- SOFTWARE_ACCESS (Secrets): "on" / "off" - poora software chalu ya band ----------
def access_on():
    """Secrets mein SOFTWARE_ACCESS na ho to chalu. off / false / no / 0 / band = band."""
    v = next((v for k, v in S.items() if str(k).strip().upper() == "SOFTWARE_ACCESS"), "on")
    return str(v).strip().lower() not in ("off", "false", "no", "0", "band", "stop", "disabled")

if not access_on():
    st.session_state["auth"] = False      # jo pehle se login hain wo bhi bahar
    _login_header(cfg("COMPANY_NAME") or "Voice LR")
    st.error("🔒 Software ka access abhi band hai.")
    st.info(str(S.get("ACCESS_MESSAGE") or "Dobara chalu karwane ke liye SSG Softech Solution se sampark karein: 9993199719"))
    st.caption("Aapka saara data surakshit hai.")
    st.stop()

login_gate()

# ---------- UI ----------
init()   # yahan, taaki saare helper functions pehle ban chuke hon (warna agla LR number galat aata tha)
st.title("🎤 बोलकर या फॉर्म भरकर LR बनाएं")
with st.expander("📲 Mobile par icon banayein – baar baar WhatsApp mein link na dhoondhein"):
    st.markdown(
        "Ek baar ye kar lein, phir mobile ki screen par software ka **icon** ban jayega. Us par tap karte hi software seedha khulega.\n\n"
        "**Android (Chrome):**\n"
        "1. Ye software **Chrome** mein kholein (WhatsApp ke andar khula ho to upar ⋮ dabakar **Open in Chrome** chunein).\n"
        "2. Chrome mein upar daayein **⋮ (teen dot)** dabayein.\n"
        "3. **Add to Home screen** (ya *Home screen par jodein*) dabayein, naam rakhein, phir **Add**.\n\n"
        "**iPhone (Safari):**\n"
        "1. Ye software **Safari** mein kholein.\n"
        "2. Neeche **Share ⬆️** button dabayein.\n"
        "3. **Add to Home Screen** chunkar **Add** dabayein.\n\n"
        "💡 Computer par: Chrome mein upar address bar ke paas ⭐ dabakar bookmark kar lein, ya ⋮ → *Cast, save and share* → **Install page as app**."
    )
st.caption("National Freight Carriers  |  SN Softech Solutions - Voice to LR")
st.caption(cfg("COMPANY_NAME"))
# Bill wala hissa ON/OFF - sirf Streamlit Secrets se (BILL_ENABLED = true / false). Customer ise nahi badal sakta.
BILL_ON = str(S.get("BILL_ENABLED", "true")).strip().lower() not in ("false", "0", "no", "off")


# ---------- PARTY LIST: naam + GSTIN + address ek baar daalo, LR aur bill mein apne aap aayega ----------
def party_page():
    st.subheader("📇 Party List")
    st.caption("Yahan party ka naam, GSTIN aur address ek baar bhar dein. Phir LR mein naam likhte/bolte hi GSTIN + city, "
               "aur Bill mein naam aate hi address + GSTIN apne aap bhar jaayega. LR ya Bill save karne par bhi party yahan apne aap judti hai.")
    try:
        p = bill_parties()
    except Exception as e:
        st.error(f"Party list nahi mili: {e}"); return
    import pandas as pd
    rows = sorted(p.values(), key=lambda v: str(v.get("name", "")).upper())
    df = pd.DataFrame([{"Party ka naam": v.get("name", ""), "GSTIN": v.get("gstin", ""), "Address": v.get("addr", "")} for v in rows],
                      columns=["Party ka naam", "GSTIN", "Address"])
    q = st.text_input("🔍 Party dhoondhein", key="party_q").strip().upper()
    if q:
        df = df[df.apply(lambda r: q in " ".join(str(x) for x in r.values).upper(), axis=1)]
    st.write(f"**{len(rows)} party saved**" + (f"  |  {len(df)} mili" if q else ""))
    df = df.reset_index(drop=True)
    show_, cc_, sig_ = act_cols(df, [{"d": ("party", n)} for n in df["Party ka naam"]], "party_ed")
    ed = st.data_editor(show_, num_rows="dynamic", use_container_width=True, hide_index=True, key=sig_ + q,
                        column_config={**cc_, "Party ka naam": st.column_config.TextColumn(required=True, width="medium"),
                                       "GSTIN": st.column_config.TextColumn(max_chars=15, width="small"),
                                       "Address": st.column_config.TextColumn(width="large")})
    st.caption("Nayi party: table ki aakhri khaali line mein likhein.  Badalna: khaane mein seedha likhein, phir Save. Hatana: line ke aakhir mein 🗑️ Delete, turant hat jaati hai.  "
               "Address mein nayi line ke liye comma (,) lagayein.")
    if st.button("💾 Party List save karein", type="primary", use_container_width=True):
        shown = {_pnorm(v) for v in df["Party ka naam"]}            # jo table mein dikh rahi thi
        new, bad = {}, []
        for k, v in p.items():                                        # search mein chhupi parties waise hi rahein
            if _pnorm(v.get("name") or k) not in shown:
                new[_pkey(v.get("name") or k)] = v
        for _, r in ed.iterrows():
            nm = re.sub(r"\s+", " ", str(r.get("Party ka naam") or "")).strip()
            if not nm or nm.lower() in ("nan", "none"):
                continue
            g = re.sub(r"\s+", "", str(r.get("GSTIN") or "")).upper()
            g = "" if g in ("NAN", "NONE") else g
            if g and not GSTIN_RE.match(g):
                bad.append(f"{nm} ({g})")
            addr = str(r.get("Address") or "").strip()
            addr = "" if addr.lower() in ("nan", "none") else addr
            old = p.get(_pkey(nm), {})
            code = state_of(g)[0] if g else ""
            new[_pkey(nm)] = {"name": nm, "addr": addr, "gstin": g,
                              "state": code if code in GST_STATES else old.get("state", ""), "tax": old.get("tax", "")}
        try:
            kept = {_pnorm(v["name"]) for v in new.values()}
            try:
                hidden = set(json.loads(kv_get(PARTY_HIDDEN_KEY) or "[]"))
            except Exception:
                hidden = set()
            hidden = (hidden | {_pnorm(v.get("name") or k) for k, v in p.items()}) - kept   # hataayi gayi parties
            kv_set(PARTY_KEY, json.dumps(new, ensure_ascii=False))
            kv_set(PARTY_HIDDEN_KEY, json.dumps(sorted(hidden), ensure_ascii=False))
            st.success(f"{len(new)} party save ho gayi.")
            if bad:
                st.warning("In GSTIN ko check karein (15 akshar hone chahiye): " + ", ".join(bad))
        except Exception as e:
            st.error(f"Save nahi hua: {e}")


# ---------- 💾 Backup / Restore (saara data ek file mein; password kabhi file mein nahi jaata) ----------
def _bk_skip(k):
    k = str(k or "")
    return k == globals().get("PW_ROW", "__APP_PASSWORD__") or "PASSWORD" in k.upper()

def _bk_sb_fetch(sb):
    import requests
    out, off = [], 0
    while True:
        r = requests.get(sb[0] + "/rest/v1/" + SB_TABLE + f"?select=lr_no,data,updated&order=lr_no.asc&limit=1000&offset={off}", headers=sb[1], timeout=60)
        _chk(r)
        part = r.json()
        out += part; off += len(part)
        if len(part) < 1000:
            return out

def backup_make():
    """Saare LR, bill, party aur settings ek JSON dict mein."""
    out = {"app": "VoiceLR", "made": dt.datetime.now().isoformat(timespec="seconds"), "version": 1,
           "rows": [], "settings": {}, "parties": []}
    sb = _sb()
    if sb:
        for x in _bk_sb_fetch(sb):
            if not _bk_skip(x.get("lr_no")):
                out["rows"].append({"lr_no": x["lr_no"], "data": x.get("data") or "", "updated": x.get("updated") or ""})
    else:
        for d in lr_all(True):
            out["rows"].append({"lr_no": d["lr_no"], "data": json.dumps(lr_pack(d), ensure_ascii=False), "updated": d.get("_updated", "")})
    with db() as c:   # Company Details aur baaki settings
        try:
            for k, v in c.execute("select k, v from settings"):
                if not _bk_skip(k):
                    out["settings"][k] = v
        except Exception:
            pass
        try:
            out["parties"] = [r[0] for r in c.execute("select name from parties")]
        except Exception:
            pass
    return out

def backup_excel(bk):
    """Padhne layak Excel: LR sheet + Bills sheet (sirf dekhne/rakhne ke liye; restore JSON se hota hai)."""
    import io
    lrs, bills = [], []
    for x in bk["rows"]:
        if str(x["lr_no"]).startswith("__"):
            continue
        try:
            d = json.loads(x["data"])
        except Exception:
            continue
        try:
            pk, pg, ds = items_summary(d.get("items") or [])
        except Exception:
            pk, pg, ds = d.get("packages", ""), d.get("packing", ""), d.get("descr", "")
        lrs.append({"LR No": d.get("lr_no", ""), "Date": d.get("date", ""), "Consignor": d.get("consignor", ""),
                    "Consignee": d.get("consignee", ""), "From": d.get("frm", ""), "To": d.get("to", ""),
                    "Truck": d.get("truck", ""), "Packages": pk, "Packing": pg, "Description": ds,
                    "Weight": d.get("weight", ""), "Freight": d.get("freight", ""), "Advance": d.get("advance", ""),
                    "Pay Type": d.get("ftype", ""), "PO No": d.get("po_no", ""), "Bill No": (d.get("bill") or {}).get("inv_no", "")})
        b = d.get("bill")
        if b:
            bills.append({"Bill No": b.get("inv_no", ""), "Bill Date": b.get("inv_date", ""), "Party": b.get("buyer", ""),
                          "LR No": d.get("lr_no", ""), "Amount": b.get("amount", "") or d.get("freight", ""),
                          "Tax": b.get("tax", ""), "Remarks": b.get("remarks", "")})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        pd.DataFrame(lrs or [{"LR No": ""}]).to_excel(w, sheet_name="LR", index=False)
        pd.DataFrame(bills or [{"Bill No": ""}]).to_excel(w, sheet_name="Bills", index=False)
    return buf.getvalue(), len(lrs), len(bills)

def backup_restore(bk):
    """Backup file ka data wapas daalta hai. Jo LR software mein abhi hain aur file mein nahi, wo nahi mitte."""
    rows = [x for x in bk.get("rows", []) if x.get("lr_no") and not _bk_skip(x.get("lr_no"))]
    n = 0
    sb = _sb()
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        for i in range(0, len(rows), 500):
            part = [{"lr_no": x["lr_no"], "data": x["data"], "updated": x.get("updated") or "2000-01-01T00:00:00Z"} for x in rows[i:i + 500]]
            r = requests.post(sb[0] + "/rest/v1/" + SB_TABLE + "?on_conflict=lr_no", headers=h, timeout=60, json=part)
            _chk(r)
        n = len([x for x in rows if not str(x["lr_no"]).startswith("__")])
    else:
        for x in rows:
            if str(x["lr_no"]).startswith("__"):
                kv_set(x["lr_no"], x["data"])
                continue
            try:
                d = json.loads(x["data"])
            except Exception:
                continue
            d.setdefault("lr_no", x["lr_no"])
            try:
                d["packages"], d["packing"], d["descr"] = items_summary(d.get("items") or [])
            except Exception:
                pass
            for k in ("consignor", "consignee"):
                d.setdefault(k, "")
            lr_save(d); n += 1
    with db() as c:
        for k, v in (bk.get("settings") or {}).items():
            if not _bk_skip(k):
                c.execute("insert or replace into settings values(?,?)", (k, v))
        for p in bk.get("parties") or []:
            try:
                c.execute("insert or ignore into parties values(?)", (p,))
            except Exception:
                pass
    try:
        _lr_cache().clear()
    except Exception:
        pass
    st.cache_data.clear()
    return n

def backup_page():
    st.subheader("💾 Data Backup / Restore")
    if "is_super" in globals() and not is_super():
        st.warning("Backup / Restore sirf Super Admin kar sakta hai.")
        return
    try:
        where = storage_mode()
    except Exception:
        where = "Supabase (online)" if _sb() else "Is computer ki file"
    st.caption(f"Data abhi yahan hai: **{where}**. Hafte mein kam se kam ek baar backup download karke mobile / computer / Google Drive mein rakh lein.")
    st.markdown("#### 1️⃣ Backup download karein")
    if st.button("📦 Backup taiyaar karein", type="primary", key="bk_make"):
        try:
            with st.spinner("Saara data ikattha ho raha hai..."):
                bk = backup_make()
                st.session_state["_bk"] = (json.dumps(bk, ensure_ascii=False).encode("utf-8"), backup_excel(bk), bk["made"])
        except Exception as e:
            st.error(f"Backup nahi ban paya: {e}")
    if st.session_state.get("_bk"):
        js, (xl, n_lr, n_bill), made = st.session_state["_bk"]
        stamp = made[:16].replace(":", "-").replace("T", "_")
        st.success(f"Backup taiyaar ({made[:16].replace('T', ' ')}): **{n_lr} LR**, **{n_bill} Bill**.")
        a, b_ = st.columns(2)
        a.download_button("⬇️ Poora Backup (.json) – restore ke liye", js, f"VoiceLR_Backup_{stamp}.json", "application/json",
                          use_container_width=True, key="bk_dl_json")
        b_.download_button("⬇️ Excel (LR + Bills) – dekhne ke liye", xl, f"VoiceLR_Data_{stamp}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key="bk_dl_xl")
        st.caption("🔒 Password backup file mein nahi jaata. JSON file sambhal kar rakhein, isme aapka poora data hai.")
    st.divider()
    st.markdown("#### 2️⃣ Backup se data wapas laayein (Restore)")
    st.caption("Pehle liya hua **.json** backup chunein. File ke LR / Bill software mein wapas aa jayenge. Jo LR abhi software mein hain aur file mein nahi, wo nahi mitenge. Same LR number ho to file wala data lag jayega.")
    up = st.file_uploader("Backup file (.json)", type=["json"], key="bk_up")
    if up is not None:
        try:
            bk = json.loads(up.getvalue().decode("utf-8"))
            assert isinstance(bk, dict) and isinstance(bk.get("rows"), list)
        except Exception:
            st.error("Ye sahi backup file nahi hai. Isi software ka '📦 Backup' wala .json file chunein.")
            return
        n = len([x for x in bk["rows"] if not str(x.get("lr_no", "")).startswith("__")])
        nb = 0
        for x in bk["rows"]:
            try:
                nb += 1 if json.loads(x.get("data") or "{}").get("bill") else 0
            except Exception:
                pass
        st.info(f"File: {str(bk.get('made', ''))[:16].replace('T', ' ')} ka backup – **{n} LR**, **{nb} Bill**.")
        ok = st.checkbox("Haan, main is backup ka data software mein wapas daalna chahta hoon", key="bk_ok")
        if st.button("♻️ Restore karein", type="primary", disabled=not ok, key="bk_restore"):
            try:
                with st.spinner("Data wapas daala ja raha hai..."):
                    cnt = backup_restore(bk)
                st.success(f"✅ {cnt} LR wapas aa gaye. 'Saved LR' / 'Saved Bills' mein dekh lein.")
            except Exception as e:
                st.error(f"Restore nahi ho paya: {e}")

# ---------- 💰 OUTSTANDING: bilty-wise / party-wise baaki, party ledger, payment entry + report ----------
PAY_PRE = "__PAY__"   # har payment ki apni alag row (do log ek saath entry karein to bhi koi entry na mite)
PAY_MODES = ["Cash", "Bank / NEFT / RTGS", "UPI", "Cheque", "Other"]

def pay_all():
    """Saari payment / purana baaki entries, date ke hisaab se."""
    sb = _sb(); raw = []
    if sb:
        import requests
        off = 0
        while True:
            r = requests.get(sb[0] + "/rest/v1/" + SB_TABLE + f"?select=lr_no,data&lr_no=like.{PAY_PRE}*&order=lr_no.asc&limit=1000&offset={off}",
                             headers=sb[1], timeout=20)
            _chk(r)
            part = r.json(); raw += [(x["lr_no"], x["data"]) for x in part]; off += len(part)
            if len(part) < 1000:
                break
    else:
        with db() as c:
            raw = list(c.execute("select k, v from settings where substr(k,1,?)=?", (len(PAY_PRE), PAY_PRE)))
    out = []
    for k, v in raw:
        if not str(k).startswith(PAY_PRE):
            continue
        try:
            p = json.loads(v)
        except Exception:
            continue
        p["id"] = k; out.append(p)
    return sorted(out, key=lambda p: (str(p.get("date", "")), p["id"]))

def pay_save(p):
    key = p.get("id") or PAY_PRE + dt.datetime.now().strftime("%Y%m%d%H%M%S%f") + _secrets.token_hex(2)
    kv_set(key, json.dumps({k: v for k, v in p.items() if k != "id"}, ensure_ascii=False))

def pay_delete(key):
    if not str(key).startswith(PAY_PRE):
        raise ValueError("Galat entry")
    sb = _sb()
    if sb:
        import requests
        _chk(requests.delete(sb[0] + "/rest/v1/" + SB_TABLE + f"?lr_no=eq.{key}", headers=sb[1], timeout=20))
        return
    with db() as c:
        c.execute("delete from settings where k=?", (key,))

def _isod(x):
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None

def os_entries(rows, pays):
    """Har bilty ki ek entry: party, rakam, mila, baaki.
    Bill bana ho to bill ki party + bill ki rakam (halting ke saath); bill na bana ho to To Pay = consignee, baaki = consignor."""
    ent, skipped, billed = [], [], set()
    byno = {_norm_no(r["lr_no"]): r for r in rows}
    for r in rows:
        b = r.get("bill") or {}
        if not b.get("inv_no"):
            continue
        lines = [x for x in (b.get("rows") or []) if str(x.get("lr_no", "") or "").strip() or brow_total(x)]
        mine, bd = [], _isod(b.get("inv_date"))
        for x in lines:
            no = str(x.get("lr_no", "") or "").strip()
            if no:
                billed.add(_norm_no(no))
            src = byno.get(_norm_no(no), {})
            mine.append({"party": str(b.get("buyer") or "").strip(), "lr": no, "bill": str(b["inv_no"]),
                         "lr_date": _isod(x.get("lr_date")) or _isod(src.get("date")), "date": bd or _isod(x.get("lr_date")) or _isod(r.get("date")),
                         "route": " - ".join(v for v in (src.get("frm", ""), src.get("to", "")) if v), "truck": src.get("truck", ""),
                         "amount": round(brow_total(x), 2), "got0": 0.0, "paid": 0.0, "why": "Bill par mila", "_adv": num(src.get("advance"))})
        got = num(b.get("amt_recd"))
        if got:            # bill ki Amt. Recd. - pehli bilty se bharte jao; zyada ho to aakhri par
            for i, e in enumerate(mine):
                g = got if i == len(mine) - 1 else min(got, e["amount"])
                e["got0"] = round(g, 2); got -= g
        else:              # Amt. Recd. khaali ho to LR ka advance
            for e in mine:
                if e["_adv"]:
                    e["got0"], e["why"] = e["_adv"], "LR ka advance"
        ent += mine
    for r in rows:
        if _norm_no(r["lr_no"]) in billed or (r.get("bill") or {}).get("inv_no"):
            continue
        ft = str(r.get("ftype", "")).strip().lower(); amt = round(lr_total(r), 2)
        if not amt:
            skipped.append(r); continue
        paid = ft == "paid"
        ent.append({"party": str(r.get("consignee" if ft == "to pay" else "consignor") or "").strip(), "lr": str(r["lr_no"]), "bill": "",
                    "lr_date": _isod(r.get("date")), "date": _isod(r.get("date")),
                    "route": " - ".join(v for v in (r.get("frm", ""), r.get("to", "")) if v), "truck": r.get("truck", ""),
                    "amount": amt, "got0": amt if paid else num(r.get("advance")), "paid": 0.0,
                    "why": "Paid LR" if paid else "LR ka advance"})
    for p in pays:
        if p.get("type") == "opening":
            ent.append({"party": str(p.get("party") or "").strip(), "lr": "Purana baaki", "bill": "", "lr_date": _isod(p.get("date")), "date": _isod(p.get("date")),
                        "route": str(p.get("note") or ""), "truck": "", "amount": round(num(p.get("amount")), 2), "got0": 0.0, "paid": 0.0, "why": ""})
    for e in ent:
        e["pk"] = _pnorm(e["party"]); e["date"] = e["date"] or dt.date.today()
    ent.sort(key=lambda e: (e["date"], e["lr_date"] or e["date"], e["lr"]))
    # payment lagao: pehle chuni hui bilty par, phir usi party ki sabse purani baaki bilty par
    byp = {}
    for e in ent:
        byp.setdefault(e["pk"], []).append(e)
    extra = {}
    for es_k, es in byp.items():      # bill/LR par baaki se zyada mila ho
        x = sum(max(e["got0"] - e["amount"], 0) for e in es)
        if x > 0.004:
            extra[es_k] = x
    rest = []
    due = lambda e: max(e["amount"] - e["got0"] - e["paid"], 0)
    def put(e, left):
        g = min(left, due(e)); e["paid"] = round(e["paid"] + g, 2); return round(left - g, 2)
    for p in pays:
        if p.get("type") == "opening":
            continue
        k = _pnorm(p.get("party")); left = round(num(p.get("amount")) + num(p.get("tds")), 2)
        for no in p.get("against") or []:
            for e in byp.get(k, []):
                if _norm_no(e["lr"]) == _norm_no(no) and left > 0:
                    left = put(e, left)
        rest.append((k, left))
    for k, left in rest + list(extra.items()):
        for e in byp.get(k, []):
            if left <= 0:
                break
            left = put(e, left)
    return ent, skipped

def os_party_sum(ent, pays, today):
    """Party-wise jod. Net baaki = kul rakam - kul mila (ledger ke barabar)."""
    out = {}
    def g(name):
        return out.setdefault(_pnorm(name), {"party": re.sub(r"\s+", " ", str(name)).strip() or "(naam nahi)", "n": 0, "amount": 0.0, "got": 0.0,
                                             "due": 0.0, "age": [0.0] * 4, "last": None})
    for e in ent:
        x = g(e["party"]); x["amount"] += e["amount"]; x["got"] += e["got0"]
        d = max(e["amount"] - e["got0"] - e["paid"], 0)
        if d > 0.004:
            x["n"] += 1; x["due"] += d
            dd = (today - e["date"]).days
            x["age"][0 if dd <= 30 else 1 if dd <= 60 else 2 if dd <= 90 else 3] += d
    for p in pays:
        if p.get("type") != "opening":
            x = g(p.get("party")); x["got"] += num(p.get("amount")) + num(p.get("tds"))
            x["last"] = max(filter(None, (x["last"], _isod(p.get("date")))), default=None)
    for x in out.values():
        x["net"] = round(x["amount"] - x["got"], 2)
        x["extra"] = round(max(x["due"] - x["net"], 0), 2)     # party ka extra jama (advance)
    return out

def os_ledger(ent, pays, pk, d_from=None, d_to=None):
    """Ek party ka khata: [date, vivran, debit, credit, balance] + opening."""
    L = []
    for e in ent:
        if e["pk"] != pk:
            continue
        if e["lr"] == "Purana baaki":
            t = "Purana baaki" + (f" - {e['route']}" if e["route"] else "")
        else:
            t = " | ".join(v for v in (f"Bill {e['bill']}" if e["bill"] else "", f"Bilty {e['lr']}" if e["lr"] else "", e["route"], e["truck"]) if v)
        L.append((e["date"], 0, t, e["amount"], 0.0))
        if e["got0"]:
            L.append((e["date"], 1, f"{e['why']} ({'Bilty ' + e['lr'] if e['lr'] else 'Bill ' + e['bill']})", 0.0, e["got0"]))
    for p in pays:
        if p.get("type") == "opening" or _pnorm(p.get("party")) != pk:
            continue
        d = _isod(p.get("date")) or dt.date.today()
        ref = " | ".join(v for v in ("Payment - " + str(p.get("mode") or ""), str(p.get("ref") or ""),
                                      ("Bilty " + ", ".join(p["against"])) if p.get("against") else "", str(p.get("note") or "")) if v)
        if num(p.get("amount")):
            L.append((d, 2, ref, 0.0, num(p.get("amount"))))
        if num(p.get("tds")):
            L.append((d, 3, "TDS / katauti", 0.0, num(p.get("tds"))))
    L.sort(key=lambda x: (x[0], x[1]))
    opening = sum(x[3] - x[4] for x in L if d_from and x[0] < d_from)
    bal, out = opening, []
    for d, _k, t, dr, cr in L:
        if (d_from and d < d_from) or (d_to and d > d_to):
            continue
        bal += dr - cr; out.append((d, t, dr, cr, round(bal, 2)))
    return round(opening, 2), out

def tbl_pdf(title, sub, heads, widths, rows, total=None, land=False, foot=""):
    """Saaf A4 report: heads = [(naam, 'l'/'r'/'c')], rakam wale number apne aap 1,23,456.00 mein."""
    W0, H0 = landscape(A4) if land else A4
    M = 28; k = (W0 - 2 * M) / sum(widths); ws = [w * k for w in widths]; fs = 8.5
    BL = (0.10, 0.12, 0.55); INK_ = (0.12, 0.12, 0.15)
    buf = io.BytesIO()
    fmt = lambda v: inr(v) if isinstance(v, float) else v.strftime("%d-%m-%Y") if isinstance(v, dt.date) else str("" if v is None else v)
    def T(c, x, y, s, sz, f="Helvetica", rgb=INK_, al="l"):
        if has_hindi(s):
            hdraw(c, x, y, s, f, sz, rgb, al); return
        c.setFillColorRGB(*rgb); c.setFont(f, sz)
        _ = {"l": c.drawString, "c": c.drawCentredString, "r": c.drawRightString}[al](x, y, s)
    def wrap(s, f, w):
        out = []
        for ln in hsplit(s, f, fs, w) or [""]:
            while hwidth(ln, f, fs) > w and len(ln) > 1:      # bahut lamba ek hi shabd
                n = len(ln)
                while n > 1 and hwidth(ln[:n], f, fs) > w:
                    n -= 1
                out.append(ln[:n]); ln = ln[n:]
            out.append(ln)
        return out
    def draw(c, pages):
        pg = 0
        def top():
            nonlocal pg
            pg += 1; y = H0 - 36
            T(c, W0 / 2, y, cfg("COMPANY_NAME").upper(), 15, "Times-Bold", BL, "c"); y -= 13
            T(c, W0 / 2, y, cfg("COMPANY_ADDRESS").replace("\n", ", "), 8, al="c"); y -= 11
            T(c, W0 / 2, y, "   ".join(v for v in (f"Mob. {cfg('MOBILES')}" if cfg("MOBILES") else "", f"GSTIN: {cfg('GSTIN')}" if cfg("GSTIN") else "") if v), 8, al="c"); y -= 20
            T(c, W0 / 2, y, title, 12.5, "Helvetica-Bold", al="c"); y -= 14
            for s in sub:
                T(c, W0 / 2, y, s, 9, al="c"); y -= 12
            y -= 2; h = 18
            c.setFillColorRGB(*BL); c.rect(M, y - h, W0 - 2 * M, h, stroke=0, fill=1); x = M
            for (hd, al), w in zip(heads, ws):
                T(c, x + 4 if al == "l" else x + w - 4 if al == "r" else x + w / 2, y - 12, hd, 8.5, "Helvetica-Bold", (1, 1, 1), al); x += w
            T(c, M, 18, "Date: " + dt.date.today().strftime("%d-%m-%Y"), 7.5)
            T(c, W0 - M, 18, f"Page {pg}" + (f" / {pages}" if pages else ""), 7.5, al="r")
            return y - h
        y = top()
        for i, r in enumerate(list(rows) + ([total] if total else [])):
            tot = total is not None and i == len(rows); f = "Helvetica-Bold" if tot else "Helvetica"
            cells = [wrap(fmt(v), f, w - 8) for v, w in zip(r, ws)]
            h = max(len(z) for z in cells) * 10.5 + 5
            if y - h < 34:
                c.showPage(); y = top()
            if tot or i % 2:
                c.setFillColorRGB(*((0.88, 0.90, 0.98) if tot else (0.965, 0.97, 0.985))); c.rect(M, y - h, W0 - 2 * M, h, stroke=0, fill=1)
            x = M
            for z, (_h, al), w in zip(cells, heads, ws):
                for j, ln in enumerate(z):
                    T(c, x + 4 if al == "l" else x + w - 4 if al == "r" else x + w / 2, y - 10.5 - j * 10.5, ln, fs, f, al=al)
                x += w
            c.setStrokeColorRGB(0.75, 0.77, 0.85); c.setLineWidth(0.4); c.line(M, y - h, W0 - M, y - h); y -= h
        if foot:
            if y < 62:
                c.showPage(); y = top()
            T(c, W0 - M - 4, y - 20, foot, 11, "Helvetica-Bold", BL, "r")
        c.showPage(); c.save(); return pg
    n = draw(canvas.Canvas(io.BytesIO(), pagesize=(W0, H0)), 0)
    c = canvas.Canvas(buf, pagesize=(W0, H0)); c.setTitle(title); draw(c, n)
    return buf.getvalue()

def tbl_xlsx(title, sub, heads, widths, rows, sumcols=(), ledger=False):
    """Wahi report Excel mein (Total / balance formula se)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
    from openpyxl.utils import get_column_letter as CL
    wb = Workbook(); ws = wb.active; ws.title = "Report"; n = len(heads)
    s = Side(style="thin", color="9E9E9E"); box = Border(left=s, right=s, top=s, bottom=s)
    for i, (t, sz) in enumerate([(cfg("COMPANY_NAME").upper(), 15), (title, 12)] + [(x, 10) for x in sub], 1):
        ws.merge_cells(start_row=i, start_column=1, end_row=i, end_column=n)
        c = ws.cell(i, 1, t); c.font = Font(name="Arial", size=sz, bold=i < 3); c.alignment = Alignment(horizontal="center")
    hr = 4 + len(sub); tot_w = sum(widths); scale = max(1.0, 105 / tot_w)
    for j, ((h, _a), w) in enumerate(zip(heads, widths), 1):
        c = ws.cell(hr, j, h); c.font = Font(name="Arial", size=10, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="1A1F8C")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True); c.border = box
        ws.column_dimensions[CL(j)].width = max(w * scale, 7)
    for i, r in enumerate(rows, hr + 1):
        for j, v in enumerate(r, 1):
            c = ws.cell(i, j); c.border = box; c.font = Font(name="Arial", size=10)
            if ledger and j == n and i > hr + 1:
                c.value = f"={CL(n)}{i-1}+{CL(n-2)}{i}-{CL(n-1)}{i}"
            else:
                c.value = v
                if isinstance(v, str):
                    c.data_type = "s"        # "=" se shuru naam formula na bane
            if isinstance(v, float):
                c.number_format = "#,##,##0.00"
            elif isinstance(v, dt.date):
                c.number_format = "dd-mm-yyyy"
            c.alignment = Alignment(vertical="center", wrap_text=True, horizontal={"l": "left", "r": "right", "c": "center"}[heads[j - 1][1]])
    if rows and sumcols:
        t = hr + len(rows) + 1
        for j in range(1, n + 1):
            c = ws.cell(t, j, "TOTAL" if j == 1 else f"=SUM({CL(j)}{hr+1}:{CL(j)}{t-1})" if j - 1 in sumcols else None)
            c.font = Font(name="Arial", size=10, bold=True); c.fill = PatternFill("solid", fgColor="E1E5FA"); c.border = box
            if j - 1 in sumcols:
                c.number_format = "#,##,##0.00" if isinstance(rows[0][j - 1], float) else "0"
    ws.freeze_panes = f"A{hr+1}"; ws.print_title_rows = f"{hr}:{hr}"; ws.page_setup.paperSize = 9; ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape" if n > 6 else "portrait"
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()

def _os_out(name, key, title, sub, heads, widths, rows, sumcols, land=False, total=None, foot="", ledger=False):
    """PDF / Print / Excel ke teen button."""
    fn = re.sub(r'[\\/:*?"<>|]+', " ", name).strip() + "_" + dt.date.today().strftime("%d-%m-%Y")
    try:
        pdf = tbl_pdf(title, sub, heads, widths, rows, total, land, foot)
        a, b_, c = st.columns(3)
        a.download_button("📄 PDF download", pdf, fn + ".pdf", "application/pdf", use_container_width=True, type="primary", key=key + "_pdf")
        with b_:
            print_button(pdf, "🖨️ Print", key + "_pr")
        c.download_button("📥 Excel download", tbl_xlsx(title, sub, heads, widths, rows, sumcols, ledger), fn + ".xlsx",
                          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True, key=key + "_xl")
    except Exception as e:
        st.error(f"Report file nahi bani: {e}")

def _os_table(heads, rows, acts=None):
    (st.dataframe if acts is None else lambda d, **k: pick_table(d, acts + [None] * (len(rows) - len(acts)), "ospt"))(pd.DataFrame([[inr(v) if isinstance(v, float) else v.strftime("%d-%m-%Y") if isinstance(v, dt.date) else "" if v is None else str(v) for v in r]
                               for r in rows], columns=[h for h, _a in heads]), hide_index=True, use_container_width=True)

def _pay_save_cb():
    ss = st.session_state; opening = ss.get("py_type") == "Purana baaki jodein"
    party = str(ss.get("py_party") or "").strip(); amt, tds = num(ss.get("py_amt")), 0 if opening else num(ss.get("py_tds"))
    if not party:
        ss["pymsg"] = ("error", "Party chunein."); return
    if amt < 0 or tds < 0 or amt + tds <= 0:
        ss["pymsg"] = ("error", "Rakam bharein."); return
    p = {"type": "opening" if opening else "payment", "party": party, "date": str(ss.get("py_date") or dt.date.today()), "amount": f"{amt:.2f}",
         "note": str(ss.get("py_note") or "").strip()}
    if not opening:
        p.update(tds=f"{tds:.2f}" if tds else "", mode=ss.get("py_mode") or "Cash", ref=str(ss.get("py_ref") or "").strip(), against=list(ss.get("py_ag") or []))
    try:
        pay_save({**p, "id": ss["py_edit"]} if ss.get("py_edit") else p)
    except Exception as e:
        ss["pymsg"] = ("error", f"Save nahi hua: {e}"); return
    ss["py_edit"] = None
    for k in ("py_amt", "py_tds", "py_ref", "py_note"):
        ss[k] = ""
    ss["py_ag"] = []
    ss["pymsg"] = ("success", f"{party}: Rs {inr(amt)}" + (f" + TDS/katauti Rs {inr(tds)}" if tds else "") + (" purana baaki jud gaya." if opening else " payment save ho gayi."))


def _py_clear():
    ss = st.session_state; ss["py_edit"] = None; ss["py_ag"] = []
    for k in ("py_amt", "py_tds", "py_ref", "py_note"):
        ss[k] = ""

def _py_edit_cb(p):
    ss = st.session_state
    ss["page"] = "💰 Outstanding"; ss["os_view"] = "➕ Payment entry"; ss["py_edit"] = p["id"]
    ss["py_type"] = "Purana baaki jodein" if p.get("type") == "opening" else "Payment mili"
    ss["py_party"] = p.get("party"); ss["py_date"] = _isod(p.get("date")) or dt.date.today()
    ss["py_amt"], ss["py_tds"] = (f"{num(p.get(k)):g}" if num(p.get(k)) else "" for k in ("amount", "tds"))
    ss["py_mode"] = p.get("mode") if p.get("mode") in PAY_MODES else PAY_MODES[0]
    ss["py_ref"], ss["py_note"], ss["py_ag"] = p.get("ref", ""), p.get("note", ""), list(p.get("against") or [])

def A_pay(p):
    return {"e": (_py_edit_cb, (p,)), "d": ("kv", (p["id"], f"{p.get('party')} ki entry delete ho gayi."))}

def _os_dates(key, first):
    a, b_ = st.columns(2)
    d1 = a.date_input("Kab se", value=first, format="DD-MM-YYYY", key=key + "_a")
    d2 = b_.date_input("Kab tak", value=dt.date.today(), format="DD-MM-YYYY", key=key + "_b")
    if d2 < d1:
        st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return None
    return d1, d2

def outstanding_page():
    ss = st.session_state; today = dt.date.today()
    st.subheader("💰 Outstanding / Payment")
    try:
        rows, pays = lr_all(True), pay_all()
    except Exception as e:
        st.error(f"Data nahi mila: {e}"); return
    ent, skipped = os_entries(rows, pays); summ = os_party_sum(ent, pays, today)
    view = st.radio("Kya dekhna hai?", ["➕ Payment entry", "👥 Party-wise baaki", "🚚 Bilty-wise baaki", "📒 Party ledger", "🧾 Payment report"], horizontal=True, key="os_view")
    k1, k2, k3 = st.columns(3)
    k1.metric("Party se lena hai", f"₹ {inr(sum(x['net'] for x in summ.values() if x['net'] > 0))}")
    k2.metric("Baaki bilty", sum(x["n"] for x in summ.values()))
    k3.metric("Party ka extra jama", f"₹ {inr(-sum(x['net'] for x in summ.values() if x['net'] < 0))}")
    if skipped:
        st.warning(f"{len(skipped)} LR mein freight nahi bhara, isliye wo outstanding mein nahi hain: " + ", ".join(str(r["lr_no"]) for r in skipped[:15]) + (" ..." if len(skipped) > 15 else ""))
    names = {k: x["party"] for k, x in summ.items() if k}
    DUE = lambda e: round(max(e["amount"] - e["got0"] - e["paid"], 0), 2)

    if view == "➕ Payment entry":
        m = ss.pop("pymsg", None)
        if m:
            _ = getattr(st, m[0])(m[1])
        st.radio("Entry", ["Payment mili", "Purana baaki jodein"], key="py_type", horizontal=True,
                 help="Purana baaki = software shuru hone se pehle ka hisaab, jo party se lena baaki hai.")
        opening = ss["py_type"] == "Purana baaki jodein"
        allp = dict(names)
        for n in party_names():
            allp.setdefault(_pnorm(n), n)
        st.selectbox("Party", sorted(allp.values(), key=str.upper), index=None, key="py_party", placeholder="Party chunein ya naam likhein", accept_new_options=True)
        pk = _pnorm(ss.get("py_party")); x = summ.get(pk)
        if x:
            st.info(f"{x['party']}: " + (f"Rs {inr(x['net'])} lena baaki hai" if x["net"] > 0 else f"Rs {inr(-x['net'])} extra jama hai" if x["net"] < 0 else "hisaab barabar hai") + f"  |  {x['n']} bilty baaki")
        c1, c2, c3 = st.columns(3)
        ss.setdefault("py_date", today); c1.date_input("Date", format="DD-MM-YYYY", key="py_date")
        c2.text_input("Purana baaki (Rs)" if opening else "Kitna mila (Rs)", key="py_amt")
        if not opening:
            c3.text_input("TDS / katauti (Rs)", key="py_tds", help="Party ne TDS ya koi katauti kaati ho to. Ye bhi baaki mein se ghategi.")
            c1, c2 = st.columns(2)
            c1.selectbox("Kaise mila", PAY_MODES, key="py_mode"); c2.text_input("Cheque / UTR number", key="py_ref")
            due = {}
            for e in ent:
                if e["pk"] == pk and pk and DUE(e) and e["lr"]:
                    due[e["lr"]] = due.get(e["lr"], 0) + DUE(e)
            if ss.get("py_edit"):
                due.update({v: due.get(v, 0) for v in ss.get("py_ag", [])})
            ss["py_ag"] = [v for v in ss.get("py_ag", []) if v in due]
            st.multiselect("Kis bilty ki payment? (khaali chhodein to sabse purani bilty se apne aap katega)", list(due), key="py_ag",
                           format_func=lambda n: f"{n} - Rs {inr(due.get(n, 0))} baaki")
        st.text_input("Note", key="py_note")
        if ss.get("py_edit"):
            st.info("✏️ Purani entry badal rahe hain. 'Badlav save karein' dabayein.")
            st.button("✖️ Badalna chhodein", on_click=_py_clear)
        st.button("💾 Badlav save karein" if ss.get("py_edit") else "💾 Save karein", type="primary", use_container_width=True, on_click=_pay_save_cb)
        if pays:
            st.divider(); st.markdown("**Likhi hui entries**")
            pv = pays[::-1]
            pick_table(pd.DataFrame([{"Date": fmt_d(p.get("date")), "Party": p.get("party"), "Kya": "Purana baaki" if p.get("type") == "opening" else "Payment", "Mila / rakam": inr(num(p.get("amount"))),
                                      "TDS / katauti": inr(num(p.get("tds"))) if num(p.get("tds")) else "", "Kaise": p.get("mode", ""), "Cheque / UTR": p.get("ref", ""), "Bilty": ", ".join(p.get("against") or []), "Note": p.get("note", "")} for p in pv]), [A_pay(p) for p in pv], "py_tbl")
            st.caption(CLICK)
        return

    asof = "Aaj tak: " + today.strftime("%d-%m-%Y")
    if view == "👥 Party-wise baaki":
        q = st.text_input("🔍 Party dhoondhein", key="os_q1").strip().lower()
        allx = st.checkbox("Jinka hisaab barabar hai wo bhi dikhayein", key="os_all")
        L = sorted([x for x in summ.values() if (allx or abs(x["net"]) > 0.004) and q in x["party"].lower()], key=lambda x: -x["net"])
        if not L:
            st.info("Koi baaki nahi."); return
        heads = [("Party", "l"), ("Bilty", "c"), ("Kul rakam", "r"), ("Mila", "r"), ("Baaki", "r"), ("0-30 din", "r"), ("31-60 din", "r"), ("61-90 din", "r"), ("90+ din", "r"), ("Extra jama", "r")]
        data = [[x["party"], x["n"], float(x["amount"]), float(x["got"]), float(x["net"])] + [float(a) for a in x["age"]] + [float(x["extra"])] for x in L]
        total = ["TOTAL", sum(x["n"] for x in L)] + [float(sum(r[j] for r in data)) for j in range(2, 10)]
        _os_table(heads, data + [total])
        st.caption("Baaki = Kul rakam - Mila. Din bill ki date se ginte hain (bill na bana ho to bilty ki date se). Minus baaki = party ka paisa extra jama hai.")
        _os_out("Party_Outstanding", "os1", "PARTY-WISE OUTSTANDING", [asof], heads, [30, 7, 15, 15, 15, 14, 14, 14, 14, 13], data, range(1, 10), True, total)
    elif view == "🚚 Bilty-wise baaki":
        c1, c2 = st.columns(2)
        pf = c1.selectbox("Party", [""] + sorted(names, key=lambda k: names[k].upper()), key="os_p2", format_func=lambda k: names.get(k, "Sabhi party"))
        q = c2.text_input("🔍 Bilty / Bill / Truck", key="os_q2").strip().lower()
        L = [e for e in ent if DUE(e) > 0.004 and (not pf or e["pk"] == pf) and q in f"{e['lr']} {e['bill']} {e['truck']} {e['party']}".lower()]
        if not L:
            st.info("Koi bilty baaki nahi."); return
        heads = [("Bilty No", "l"), ("Bilty date", "c"), ("Bill No", "l"), ("Party", "l"), ("Kahan se - kahan", "l"), ("Truck", "l"), ("Rakam", "r"), ("Mila", "r"), ("Baaki", "r"), ("Din", "c")]
        data = [[e["lr"], e["lr_date"], e["bill"], e["party"], e["route"], e["truck"], float(e["amount"]), float(e["amount"] - DUE(e)), float(DUE(e)), (today - e["date"]).days] for e in L]
        total = ["TOTAL", "", "", f"{len(L)} bilty", "", ""] + [float(sum(r[j] for r in data)) for j in (6, 7, 8)] + [""]
        by_ = {_norm_no(r["lr_no"]): r for r in rows}
        _os_table(heads, data + [total], [A_lr(by_.get(_norm_no(e["lr"]))) for e in L])
        adv = round(sum(x["extra"] for k, x in summ.items() if not pf or k == pf), 2)
        if adv and not q:
            st.caption(f"Party ka extra jama Rs {inr(adv)} alag hai, wo is list mein nahi ghata.")
        _os_out("Bilty_Outstanding" + ("_" + names[pf] if pf else ""), "os2", "BILTY-WISE OUTSTANDING", [names[pf] if pf else "Sabhi party", asof], heads,
                [12, 11, 9, 26, 24, 14, 13, 13, 13, 6], data, (6, 7, 8), True, total)
    elif view == "📒 Party ledger":
        pk = st.selectbox("Party", sorted(names, key=lambda k: names[k].upper()), index=None, key="os_p3", format_func=lambda k: names.get(k, ""), placeholder="Party chunein")
        if not pk:
            st.info("Ledger dekhne ke liye party chunein."); return
        fy = dt.date(today.year if today.month >= 4 else today.year - 1, 4, 1)
        ds = _os_dates("os3", fy)
        if not ds:
            return
        op, L = os_ledger(ent, pays, pk, *ds); end = L[-1][4] if L else op
        heads = [("Date", "c"), ("Vivran", "l"), ("Rakam (Dr)", "r"), ("Mila (Cr)", "r"), ("Balance", "r")]
        data = [[ds[0], "Opening balance", 0.0, 0.0, float(op)]] + [[d, t, float(a), float(b_), float(c)] for d, t, a, b_, c in L]
        total = ["", "TOTAL", float(sum(x[2] for x in L)), float(sum(x[3] for x in L)), float(end)]
        _os_table(heads, data + [total])
        foot = f"Lena baaki: Rs {inr(end)}" if end > 0 else f"Party ka extra jama: Rs {inr(-end)}" if end < 0 else "Hisaab barabar"
        st.markdown(f"**{foot}**")
        _os_out("Ledger_" + names[pk], "os3", "PARTY LEDGER", [names[pk], f"{ds[0].strftime('%d-%m-%Y')} se {ds[1].strftime('%d-%m-%Y')}"], heads,
                [12, 46, 15, 15, 16], data, (2, 3), False, total, foot, True)
    else:
        ds = _os_dates("os4", today.replace(day=1))
        if not ds:
            return
        pv = [p for p in pays if p.get("type") != "opening" and ds[0] <= (_isod(p.get("date")) or today) <= ds[1]]
        c1, c2 = st.columns(2)
        pn = names
        pf = c1.selectbox("Party", [""] + sorted(pn, key=lambda k: pn[k].upper()), key="os_p4", format_func=lambda k: pn.get(k, "Sabhi party"))
        md = c2.selectbox("Kaise mila", ["Sabhi"] + PAY_MODES, key="os_m4")
        pv = [p for p in pv if (not pf or _pnorm(p.get("party")) == pf) and (md == "Sabhi" or p.get("mode") == md)]
        if not pv:
            st.info("Is samay mein koi payment entry nahi hai."); return
        heads = [("Date", "c"), ("Party", "l"), ("Kaise mila", "l"), ("Cheque / UTR", "l"), ("Bilty", "l"), ("Note", "l"), ("Mila", "r"), ("TDS / katauti", "r"), ("Kul", "r")]
        data = [[_isod(p.get("date")), p.get("party"), p.get("mode", ""), p.get("ref", ""), ", ".join(p.get("against") or []) or "Purani se", p.get("note", ""),
                 float(num(p.get("amount"))), float(num(p.get("tds"))), float(num(p.get("amount")) + num(p.get("tds")))] for p in pv]
        total = ["", f"TOTAL ({len(pv)} payment)", "", "", "", ""] + [float(sum(r[j] for r in data)) for j in (6, 7, 8)]
        _os_table(heads, data + [total], [A_pay(p) for p in pv]); st.caption(CLICK)
        st.caption("Isme 'Payment entry' se daali hui payment aati hain. Bill ki Amt. Recd. aur LR ka advance Party ledger mein dikhte hain.")
        _os_out("Payment_Report", "os4", "PARTY PAYMENT REPORT", [pn.get(pf, "Sabhi party"), f"{ds[0].strftime('%d-%m-%Y')} se {ds[1].strftime('%d-%m-%Y')}"], heads,
                [11, 26, 15, 15, 16, 16, 14, 12, 14], data, (6, 7, 8), True, total)

# ===================== TURANT DELETE + "WAPAS LAAYEIN" + HAR LINE MEIN EDIT / DELETE =====================
# Ek click = delete (kuch poochha nahi jaata). Usi page par "Wapas laayein" se entry jaisi thi waisi hi laut aati hai.
HAS_BTN = hasattr(st.column_config, "ButtonColumn")   # list ke andar button (naya Streamlit)
CLICK = "👉 Har line ke aakhir mein ✏️ Edit aur 🗑️ Delete hai (mobile par list ko side mein khiskayein)." if HAS_BTN else "👆 Line par click karein, neeche Edit aur Delete aayega."
_FULL = {"width": "stretch"} if tuple(int(x) for x in re.findall(r"\d+", st.__version__)[:2]) >= (1, 52) else {"use_container_width": True}

def _can_del():
    return True

def _row_url(sb):
    return sb[0] + "/rest/v1/" + SB_TABLE

def _row_get(key):
    """Database ki ek poori line jaisi hai waisi (na ho to None)."""
    sb = _sb(); key = str(key)
    if sb:
        import requests
        r = requests.get(_row_url(sb), headers=sb[1], params={"select": "lr_no,data,updated", "lr_no": "eq." + key}, timeout=20)
        _chk(r); j = r.json()
        return j[0] if j else None
    with db() as c:
        if key.startswith("__"):
            r = c.execute("select v from settings where k=?", (key,)).fetchone()
            return {"data": r[0]} if r else None
        c.row_factory = sqlite3.Row
        r = c.execute("select * from lr where lr_no=?", (key,)).fetchone()
        return dict(r) if r else None

def _row_put(key, row):
    sb = _sb(); key = str(key)
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "resolution=merge-duplicates"
        _chk(requests.post(_row_url(sb), headers=h, params={"on_conflict": "lr_no"}, json={"lr_no": key, "data": row["data"], "updated": row["updated"]}, timeout=20))
        return
    with db() as c:
        if key.startswith("__"):
            c.execute("insert or replace into settings(k, v) values(?,?)", (key, row["data"]))
        else:
            ks = list(row)
            c.execute(f"insert or replace into lr({','.join(ks)}) values({','.join('?' * len(ks))})", [row[k] for k in ks])

def _row_del(key):
    sb = _sb(); key = str(key)
    if sb:
        import requests
        h = dict(sb[1]); h["Prefer"] = "return=representation"
        r = requests.delete(_row_url(sb), headers=h, params={"lr_no": "eq." + key}, timeout=20)
        _chk(r)
        if not r.json():
            raise RuntimeError("Supabase ne entry nahi hatayi")
        return
    with db() as c:
        c.execute("delete from settings where k=?" if key.startswith("__") else "delete from lr where lr_no=?", (key,))

def _row_edit(ops, key, fn):
    """Line ka data badlo; purani line 'Wapas laayein' ke liye yaad rakho."""
    r = _row_get(key)
    if not r or not r.get("data"):
        raise RuntimeError(f"{key} nahi mila")
    ops.append((key, r)); d = json.loads(r["data"]); fn(d)
    n = dict(r, data=json.dumps(d, ensure_ascii=False))
    if not str(key).startswith("__"):
        n["updated"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if _sb() else dt.datetime.now().isoformat(timespec="seconds")
    _row_put(key, n)

def _row_drop(ops, key):
    r = _row_get(key)
    if not r:
        raise RuntimeError("ye entry ab list mein nahi hai")
    ops.append((key, r)); _row_del(key)

def _undo_ops(ops):
    for o in reversed(ops):
        if callable(o):
            o()
        else:
            _row_put(*o)

def _fresh():
    """Delete / wapas ke baad har list taaza ho."""
    st.cache_data.clear()
    pass

def _all_lr():
    return lr_all(True)

def _bill_auto(ds):
    """Bill ke wo khaane jo LR se apne aap bharte hain."""
    return {}

def _bill_unlink(inv, lrs, ops):
    pass

def _bill_del(rows, main, ops):
    """Bill hatao. LR rehte hain."""
    n = _norm_no(main["lr_no"]); inv = str((main.get("bill") or {}).get("inv_no", ""))
    for x in rows:
        if _norm_no((x.get("billed_in") or {}).get("lr")) == n:
            _row_edit(ops, x["lr_no"], lambda d: d.pop("billed_in", None))
    _row_edit(ops, main["lr_no"], lambda d: d.pop("bill", None))
    _bill_unlink(inv, [], ops)
    return inv

def _trim(x):
    return f"{x:.2f}".rstrip("0").rstrip(".") if x else ""

def _bill_drop(rows, main, n, ops):
    """Kai LR wale bill se ek LR nikaalo; bill baaki LR ka bana rehta hai. Bill hi hat gaya to uska number lautata hai."""
    b = json.loads(json.dumps(main["bill"])); by = {_norm_no(x["lr_no"]): x for x in rows}; m = _norm_no(main["lr_no"])
    own = "rows" if b.get("rows") else "lines"
    ls = b["rows"] if own == "rows" else bill_lines(main, b)
    keep = [x for x in ls if _norm_no(x.get("lr_no")) != n]
    left = [by[k] for k in dict.fromkeys(_norm_no(x.get("lr_no")) for x in keep) if k in by and (k == m or not by[k].get("bill"))]
    if not keep or not left:
        return _bill_del(rows, main, ops)
    head = main if m != n else left[0]
    if own == "rows":
        b["rows"] = keep
    else:
        was = _bill_auto([by[_norm_no(x.get("lr_no"))] for x in ls if _norm_no(x.get("lr_no")) in by]); now = _bill_auto(left)
        for k, v in now.items():      # haath se badla hua mat chhedo
            if k in b and str(b.get(k) or "").strip().upper() == str(was.get(k) or "").strip().upper():
                b[k] = v
        b["lines"] = keep; b["lrs"] = [str(x.get("lr_no")) for x in keep]
        for k in ("rate", "runit", "descr", "hamali", "extra", "fr", "oth", "pickup"):
            if k in b:
                b[k] = keep[0].get(k, "")
        if "qty" in b:
            b["qty"] = keep[0].get("qty", "") if len(keep) == 1 else qty_total(keep)
        b["amount"] = _trim(round(sum(num(x.get("amount")) + sum(num(x.get(k)) for k in ()) for x in keep), 2))
    h = _norm_no(head["lr_no"])
    for x in [main] if h == m else left if own == "lines" else [head]:
        def fn(d, me=_norm_no(x["lr_no"]) == h):
            if me:
                d["bill"] = b; d.pop("billed_in", None)
            else:
                d.pop("bill", None); d["billed_in"] = {"inv_no": b.get("inv_no", ""), "lr": head["lr_no"]}
        _row_edit(ops, x["lr_no"], fn)
    return ""

def _lr_unlink(n, ops):
    """LR se judi payment / kharcha / challan ka link hatao. Paisa hisab mein rehta hai."""
    return ""

def _bill_of(rows, n):
    """LR n jis bill mein hai, us bill wali LR (ya None)."""
    d = next((x for x in rows if _norm_no(x["lr_no"]) == n), None) or {}
    if (d.get("bill") or {}).get("inv_no"):
        return d
    k = _norm_no((d.get("billed_in") or {}).get("lr"))
    return next((x for x in rows if x.get("bill") and ((k and _norm_no(x["lr_no"]) == k) or
                 any(_norm_no(y.get("lr_no")) == n for y in x["bill"].get("rows") or [] if isinstance(y, dict)))), None)

def _lr_del(no, ops):
    """Ek LR hatao; bill mein ho to bill se bhi nikal jaata hai (akela LR ho to bill bhi)."""
    n = _norm_no(no); d = next((x for x in lr_all() if _norm_no(x["lr_no"]) == n), None)
    if not d:
        raise RuntimeError("ye LR ab list mein nahi hai")
    rows = _all_lr(); more = ""
    me = _row_get(d["lr_no"])
    if not me:
        raise RuntimeError("ye LR ab list mein nahi hai")
    ops.append((d["lr_no"], me))
    main = _bill_of(rows, n)
    if main:
        inv = str(main["bill"].get("inv_no", ""))
        more = f" Uska Bill {inv} bhi delete ho gaya." if _bill_drop(rows, main, n, ops) else f" Bill {inv} ab baaki LR ka hai."
    more += _lr_unlink(n, ops) or ""
    _row_del(d["lr_no"])
    return more

def _party_del(k, ops):
    p = json.loads(kv_get(PARTY_KEY) or "{}"); nm = _pnorm(k); hit = {a: b for a, b in p.items() if _pnorm(b.get("name") or a) == nm}
    was = nm in json.loads(kv_get(PARTY_HIDDEN_KEY) or "[]")
    def hide(on):      # LR mein naam ho to bhi hatai gayi party list mein wapas na aaye
        h = set(json.loads(kv_get(PARTY_HIDDEN_KEY) or "[]")); h = h | {nm} if on else h - {nm}
        kv_set(PARTY_HIDDEN_KEY, json.dumps(sorted(h), ensure_ascii=False))
    def back():
        kv_set(PARTY_KEY, json.dumps({**(q := json.loads(kv_get(PARTY_KEY) or "{}")), **{a: b for a, b in hit.items() if a not in q}}, ensure_ascii=False)); hide(was); _lr_parties.clear()
    ops.append(back); hide(True); kv_set(PARTY_KEY, json.dumps({a: b for a, b in p.items() if a not in hit}, ensure_ascii=False))
    return f"Party {k} delete ho gayi."

def _reg_del(v, ops):
    idx, no = v; rows = json.loads(kv_get(REG_KEY) or "[]")
    if not (0 <= idx < len(rows) and _norm_no(rows[idx].get("lr_no")) == _norm_no(no)):
        idx = next((i for i, r in enumerate(rows) if _norm_no(r.get("lr_no")) == _norm_no(no)), -1)
    if idx < 0:
        raise RuntimeError("ye entry ab register mein nahi hai")
    rec = rows.pop(idx); reg_manual_save(rows); st.session_state["rg_edit"] = None
    def back():
        rs = json.loads(kv_get(REG_KEY) or "[]"); rs.insert(min(idx, len(rs)), rec); reg_manual_save(rs)
    ops.append(back)
    return f"LR {rec.get('lr_no')} register se delete ho gayi."

def _undo_cb():
    ss = st.session_state; u = ss.pop("undo", None)
    if not u:
        return
    try:
        if u["lr"] and _row_get(u["lr"]):
            raise RuntimeError(f"LR {u['lr']} number se nayi LR ban chuki hai")
        _undo_ops(u["ops"]); ss["delmsg"] = ("success", "Wapas aa gaya.")
    except Exception as e:
        ss["undo"] = u; ss["delmsg"] = ("error", f"Wapas nahi aaya: {e}.")
    _fresh(); ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1

def _delete_cb(kind, no):
    ss = st.session_state; ops = []; lr = ""
    try:
        if not _can_del():
            raise PermissionError("delete sirf Super Admin kar sakta hai")
        if kind == "bill":
            rows = _all_lr(); main = next((x for x in lr_all(True) if _norm_no(x["lr_no"]) == _norm_no(no) and x.get("bill")), None)
            if not main:
                raise RuntimeError("ye bill ab list mein nahi hai")
            msg = f"Bill {_bill_del(rows, main, ops)} delete ho gaya. Uske LR saved hain."
        elif kind == "party":
            msg = _party_del(no, ops)
            if ss.get("pt_pick") == no:
                ss["pt_pick"] = "__new__"; _pt_load_cb()
        elif kind == "reg":
            msg = _reg_del(no, ops)
        elif kind == "kv":
            key, msg = no; _row_drop(ops, key)
            if ss.get("fin_edit") and key.endswith(str(ss["fin_edit"])):
                ss["fin_edit"] = None; ss["fin_gen"] = ss.get("fin_gen", 0) + 1
        else:
            lr = str(no); msg = f"LR {no} delete ho gaya." + _lr_del(no, ops)
            if _norm_no(ss.get("edit_lr")) == _norm_no(no):
                reset_form()          # form mein khula tha - galti se dobara save na ho
    except Exception as e:
        try:   # beech mein ruka to jo badla tha use wapas karo
            _undo_ops(ops)
        except Exception:
            pass
        _fresh(); ss["delmsg"] = ("error", f"Delete nahi hua: {e}."); return
    _fresh()
    ss["undo"] = {"ops": ops, "msg": msg, "page": ss.get("page"), "lr": lr}
    ss["bill_lr"] = ss["b_for"] = None
    for k in ("b_pick", "lr_pick", "sb_pick", "b_open_no"):
        ss.pop(k, None)
    ss["lr_jump"] = ss["sb_jump"] = ""
    ss["_tbl_gen"] = ss.get("_tbl_gen", 0) + 1   # list ka purana selection hatao

def _del_msg():
    ss = st.session_state
    if "delmsg" in ss:
        k_, t_ = ss.pop("delmsg"); getattr(st, k_)(t_)
    u = ss.get("undo")
    if u and u["page"] != ss.get("page"):
        ss.pop("undo"); u = None
    if u:
        c1, c2 = st.columns([3, 1])
        c1.success("🗑️ " + u["msg"]); c2.button("↩️ Wapas laayein", key="undo_btn", on_click=_undo_cb, **_FULL)

def delete_ui(kind, no, label, note="", k=""):
    """Ek click = turant delete."""
    if _can_del():
        st.button(f"🗑️ {label} Delete karein", key=f"del_{kind}_{no}{k}", help=note or None, on_click=_delete_cb, args=(kind, no), **_FULL)

def _tbl_sig(df):
    """List badalte hi purana click hat jaaye - warna wahi line number doosri entry par lag jaata."""
    return f"{hashlib.md5(df.to_csv(index=False).encode('utf-8')).hexdigest()[:12]}_{st.session_state.get('_tbl_gen', 0)}"

def _click_wins(sel, jump, last):
    """List mein nayi line par click hua to upar likha purana number hata do."""
    ss = st.session_state
    if sel and sel != ss.get(last):
        ss[jump] = ""
    ss[last] = list(sel or [])

def _row_cb(ck, acts, which):
    c = st.session_state.get(ck)
    x = acts[c["row"]].get(which) if c and c["row"] < len(acts) else None
    if x and which == "d":
        _delete_cb(*x)
    elif x:
        x[0](*x[1])

def act_cols(df, acts, key):
    """Har line ke aakhir mein Edit aur Delete button. acts[i] = {"e": (function, args), "d": (kind, no)}, na ho to None."""
    sig = f"{key}_{_tbl_sig(df)}"
    if not HAS_BTN:
        return df, {}, sig
    df = df.copy(); cc = {}
    for w, h, lab in (("e", "Edit", "✏️ Edit"), ("d", "Delete", "🗑️ Delete")):
        if w == "d" and not _can_del() or not any(x and x.get(w) for x in acts):
            continue
        df[h] = [lab if x and x.get(w) else None for x in acts]
        cc[h] = st.column_config.ButtonColumn(h, width=92, type="secondary", key=f"{w}_{sig}", on_click=_row_cb, args=(f"{w}_{sig}", [x or {} for x in acts], w))
    return df, cc, sig

def pick_table(df, acts, key):
    acts = list(acts); d, cc, sig = act_cols(df, acts, key)
    if HAS_BTN:
        st.dataframe(d, hide_index=True, column_config=cc, key=sig, **_FULL)
        return
    try:      # purana Streamlit: chuni hui line ke button neeche
        ev = st.dataframe(d, hide_index=True, on_select="rerun", selection_mode="single-row", key=sig, **_FULL)
        s = list(ev.selection.rows) if ev is not None else []
    except TypeError:
        st.dataframe(d, hide_index=True, **_FULL); s = []
    x = acts[s[0]] if s and s[0] < len(acts) else None
    if x:
        c1, c2 = st.columns(2)
        if x.get("e"):
            c1.button("✏️ Edit", key="re_" + key, on_click=x["e"][0], args=x["e"][1], **_FULL)
        if x.get("d") and _can_del():
            c2.button("🗑️ Delete", key="rd_" + key, on_click=_delete_cb, args=x["d"], **_FULL)

def sel_table(df, acts, key):
    """Edit / Delete wali list jisme line par click karke bhi chun sakte hain. Chuni hui rows lautata hai."""
    st.caption(CLICK)
    try:
        d, cc, sig = act_cols(df, list(acts), key)
        ev = st.dataframe(d, hide_index=True, on_select="rerun", selection_mode="single-row", key=sig, column_config=cc, **_FULL)
        return list(ev.selection.rows) if ev is not None else []
    except TypeError:   # bahut purana Streamlit
        st.dataframe(df, hide_index=True, **_FULL)
        return []

def A_lr(r):
    return {"e": (edit_lr_cb, (r,)), "d": ("lr", str(r["lr_no"]))} if r else None

def A_bill(r):
    return {"e": (open_bill_cb, (r["lr_no"],)), "d": ("bill", str(r["lr_no"]))}

def _pt_edit_cb(k):
    ss = st.session_state; ss["pt_pick"] = k; _pt_load_cb()
    ss["delmsg"] = ("info", f"✏️ {ss.get('pt_name') or 'Party'}: neeche form mein khul gayi hai. Badalkar Save karein.")

def A_party(k):
    return {"e": (_pt_edit_cb, (k,)), "d": ("party", k)}

def _reg_edit_cb(r):
    ss = st.session_state; ss["rg_edit"] = r["idx"]
    try:
        ss["rg_date"] = dt.date.fromisoformat(r["date"])
    except ValueError:
        pass
    for k, f in (("rg_lr", "lr_no"), ("rg_cnor", "consignor"), ("rg_cnee", "consignee"), ("rg_frm", "frm"), ("rg_place_to", "to"), ("rg_truck", "truck")):
        ss[k] = str(r.get(f, "") or "")
    ss["delmsg"] = ("info", f"✏️ LR {r.get('lr_no')}: form mein khul gayi hai. Badalkar 'Badlav save karein' dabayein.")

def _reg_put(rows, new):
    """Edit chal raha ho to wahi entry badlo, warna nayi jodo."""
    ed = st.session_state.get("rg_edit")
    if ed is not None and 0 <= ed < len(rows):
        rows[ed] = {**rows[ed], **{k: v for k, v in new.items() if k not in ("branch", "br")}}
    else:
        rows.append(new)

def A_regs(rows):
    by = {_norm_no(x["lr_no"]): x for x in lr_all()}
    return [{"e": (_reg_edit_cb, (dict(r),)), "d": ("reg", (r["idx"], str(r["lr_no"])))} if r.get("src") == "Form" else A_lr(by.get(_norm_no(r["lr_no"]))) for r in rows]

# ===================== REPORTS: PDF + EXCEL =====================
# Har report wahi data dikhati hai jo software mein pehle se hai. table = {"title", "heads": [(naam, chaudai, kism)], "rows", "total"}
# kism: t = likha hua, d = date, c = beech mein, n = ginti, r = rakam. total = True ho to n / r ka jod neeche.
_XL = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

def _rk_txt(v, k):
    if v is None or v == "":
        return ""
    if isinstance(v, dt.date):
        return v.strftime("%d-%m-%Y")
    if k == "r" and isinstance(v, (int, float)):
        return inr(v)
    if k == "n" and isinstance(v, (int, float)):
        return f"{v:,.3f}".rstrip("0").rstrip(".") if v % 1 else f"{int(v)}"
    return re.sub(r"\s*\n\s*", ", ", str(v)).replace("→", "-").replace("₹", "Rs ").replace("–", "-").replace("\u200b", "").strip()

def _rk_total(t):
    out = []
    for i, (_h, _w, k) in enumerate(t["heads"]):
        vs = [r[i] for r in t["rows"] if isinstance(r[i], (int, float))]
        out.append(round(sum(vs), 2) if k in "nr" and vs and _h not in t.get("nosum", ()) else "")
    if out and out[0] == "":
        out[0] = "TOTAL"
    return out

def _rk_head():
    g = lambda k: str(cfg(k) or "").strip()
    return g("COMPANY_NAME"), re.sub(r"\s*\n\s*", ", ", g("COMPANY_ADDRESS")), " | ".join(x for x in (f"GSTIN: {g('GSTIN')}" if g("GSTIN") else "", f"Mob: {g('MOBILES')}" if g("MOBILES") else "") if x)

def _rk_uni(items):
    """Hindi / Gujarati likhawat: har alag shabd-samuh ek chhote page par, font ek hi baar. items = [(html, chaudai, unchai)]"""
    try:
        import pymupdf as mu
    except ImportError:
        import fitz as mu
    buf = io.BytesIO(); wr = mu.DocumentWriter(buf)
    for h, w, ht in items:
        rc = mu.Rect(0, 0, w, ht + 2); dev = wr.begin_page(rc); t = mu.Story(h, user_css="body{margin:0;padding:0}", em=8); t.place(mu.Rect(0, 2, w, ht + 2)); t.draw(dev); wr.end_page()
    wr.close(); d = mu.open("pdf", buf.getvalue())
    return mu, d

@st.cache_data(ttl=900, max_entries=30, show_spinner=False)
def _rk_pdf(head, title, sub, tables, metrics):
    from html import escape
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas
    wide = max(sum(h[1] for h in t["heads"]) for t in tables) > 560
    W, H = (842, 595) if wide else (595, 842)
    M, SZ, LH = 24, 7.8, 10.2
    buf = io.BytesIO(); C = canvas.Canvas(buf, pagesize=(W, H)); C.setTitle(title); S_ = {"y": 0.0, "n": 0}; late, wm, lm = [], {}, {}
    DARK, SOFT, ZEB, LINE = (.17, .24, .36), (.88, .91, .95), (.97, .975, .985), (.72, .75, .8)
    def lat(s):
        if s not in lm:
            lm[s] = all(ord(ch) < 256 for ch in s)
        return lm[s]
    def tw(s, sz, b):
        k = (s, sz, b)
        if k not in wm:
            wm[k] = stringWidth(s, "Helvetica-Bold" if b else "Helvetica", sz) if lat(s) else len(s) * sz * .56
        return wm[k]
    def wrap(s, w, sz, b):
        if not s or tw(s, sz, b) <= w:
            return [s]
        out, cur = [], ""
        for word in s.split(" "):
            if tw((cur + " " + word).strip(), sz, b) <= w:
                cur = (cur + " " + word).strip(); continue
            if cur:
                out.append(cur)
            while tw(word, sz, b) > w and len(word) > 1:      # lamba shabd tod do
                k = len(word) - 1
                while k > 1 and tw(word[:k], sz, b) > w:
                    k -= 1
                out.append(word[:k]); word = word[k:]
            cur = word
        return out + ([cur] if cur else [])
    def put(x, y, w, lines, sz, b=False, al="l", col=(0, 0, 0)):
        """y = pehli line ka upar"""
        if all(map(lat, lines)):
            C.setFillColorRGB(*col); C.setFont("Helvetica-Bold" if b else "Helvetica", sz)
            for i, s in enumerate(lines):
                k = tw(s, sz, b); C.drawString(x if al == "l" else x + (w - k) / 2 if al == "c" else x + w - k, H - (y + sz + i * sz * 1.3), s)
        else:
            late.append((S_["n"] - 1, x, y - 1, (f'<p style="margin:0;font-family:sans-serif;font-size:{sz}px;line-height:1.15;{"font-weight:bold;" if b else ""}text-align:{dict(l="left", c="center", r="right")[al]};color:rgb({",".join(str(int(v * 255)) for v in col)})">{escape(" ".join(lines))}</p>', round(w, 1), round(len(lines) * sz * 1.35 + 6, 1))))
    def box(x, y, w, h, fill=None, line=LINE):
        C.setStrokeColorRGB(*line); C.setLineWidth(.5)
        if fill:
            C.setFillColorRGB(*fill)
        C.rect(x, H - y - h, w, h, stroke=1, fill=1 if fill else 0)
    def close():
        if S_["n"]:
            put(M, H - 20, W - 2 * M, [f"Page {S_['n']}"], 7, al="r", col=(.4, .4, .4)); put(M, H - 20, W - 2 * M, [title], 7, col=(.4, .4, .4)); C.showPage()
    def page():
        close(); S_["n"] += 1; S_["y"] = 22
    page()
    put(M, S_["y"], W - 2 * M, [head[0].upper()], 17, True, "c", DARK); S_["y"] += 24
    for s in head[1:]:
        if s:
            ls = wrap(s, W - 2 * M, 8, False); put(M, S_["y"], W - 2 * M, ls, 8, al="c"); S_["y"] += 11 * len(ls)
    S_["y"] += 5; box(M, S_["y"], W - 2 * M, 21, DARK, DARK)
    put(M + 7, S_["y"] + 4, (W - 2 * M) * .6, [title.upper()], 11, True, col=(1, 1, 1)); put(M + (W - 2 * M) * .5, S_["y"] + 5, (W - 2 * M) * .5 - 7, wrap(sub, (W - 2 * M) * .5 - 7, 9, True)[:1], 9, True, "r", (1, 1, 1)); S_["y"] += 27
    if metrics:
        w = (W - 2 * M) / len(metrics)
        for i, (a, v) in enumerate(metrics):
            box(M + i * w, S_["y"], w, 31, SOFT); put(M + i * w, S_["y"] + 4, w, [str(a)], 7.5, al="c"); put(M + i * w, S_["y"] + 14, w, [v if isinstance(v, str) else "Rs " + inr(v)], 11, True, "c", (.72, .1, .1) if not isinstance(v, str) and v < 0 else (0, 0, 0))
        S_["y"] += 38
    for t in tables:
        hs = t["heads"]; k = (W - 2 * M) / sum(h[1] for h in hs); ws = [h[1] * k for h in hs]; sz = SZ if k >= .8 else max(5.8, SZ * k / .8); lh = sz * 1.31      # bahut column = chhote akshar
        need = [tw("00-00-0000", sz, False) + 6.5 if h[2] == "d" else 0 for h in hs]; short = sum(max(0, n - w) for n, w in zip(need, ws)); free = sum(w for n, w, h in zip(need, ws, hs) if h[2] == "t") or 1      # date ek hi line mein
        ws = [max(n, w) if n else w - short * w / free if h[2] == "t" else w for n, w, h in zip(need, ws, hs)]; al = [dict(r="r", n="r", d="c", c="c").get(h[2], "l") for h in hs]
        def header():
            ls = [wrap(h[0], w - 5, sz, True) for h, w in zip(hs, ws)]; hh = max(map(len, ls)) * lh + 6; x = M
            for l_, w in zip(ls, ws):
                box(x, S_["y"], w, hh, DARK); put(x + 2.5, S_["y"] + 2.5, w - 5, l_, sz, True, "c", (1, 1, 1)); x += w
            S_["y"] += hh
        if S_["y"] > H - 95:
            page()
        if t.get("title"):
            put(M, S_["y"], W - 2 * M, [t["title"]], 10, True, col=DARK); S_["y"] += 16
        header()
        body = [(r, False) for r in t["rows"]] + ([(_rk_total(t), True)] if t.get("total") and t["rows"] else [])
        if not t["rows"]:
            put(M, S_["y"] + 5, W - 2 * M, ["Is samay mein koi entry nahi."], 8.5); S_["y"] += 20
        for n, (r, tot) in enumerate(body):
            ls = [wrap(_rk_txt(v, h[2]), w - 5, sz, tot) for v, h, w in zip(r, hs, ws)]; hh = max(max(map(len, ls)), 1) * lh + 4.5
            if S_["y"] + hh > H - 30:
                page(); header()
            x = M
            for i, (l_, w) in enumerate(zip(ls, ws)):
                box(x, S_["y"], w, hh, SOFT if tot else ZEB if n % 2 else None)
                put(x + 2.5, S_["y"] + 1.5, w - 5, l_, sz, tot, al[i], (.72, .1, .1) if hs[i][2] == "r" and isinstance(r[i], (int, float)) and r[i] < 0 else (0, 0, 0)); x += w
            S_["y"] += hh
        S_["y"] += 13
    close(); C.save()
    if not late:
        return buf.getvalue()
    uq = list(dict.fromkeys(x[3] for x in late)); mu, src = _rk_uni(uq); ix = {u: i for i, u in enumerate(uq)}; doc = mu.open("pdf", buf.getvalue())
    for pn, x, y, it in late:
        if ix[it] < src.page_count:
            doc[pn].show_pdf_page(mu.Rect(x, y, x + it[1], y + it[2] + 2), src, ix[it])
    try:
        doc.subset_fonts()
    except Exception:
        pass
    return doc.tobytes(garbage=3, deflate=True)

@st.cache_data(ttl=900, max_entries=30, show_spinner=False)
def _rk_xlsx(head, title, sub, tables, metrics):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter as GL
    s_ = Side(style="thin", color="B5BBC6"); bx = Border(left=s_, right=s_, top=s_, bottom=s_); F = lambda **k: Font(name="Arial", **k)
    wb = Workbook(); wb.remove(wb.active); used = set()
    def text(c, v):
        c.value = v
        if isinstance(v, str):
            c.data_type = "s"      # naam formula na ban jaaye
    for t in tables:
        nm = re.sub(r"[\[\]:*?/\\']", " ", t.get("sheet") or t.get("title") or title)[:28].strip() or "Report"; b, i = nm, 2
        while nm.lower() in used:
            nm = f"{b[:25]} {i}"; i += 1
        used.add(nm.lower()); ws = wb.create_sheet(nm); hs = t["heads"]; nc = max(len(hs), 2)
        top = [(head[0].upper(), 15, True), (head[1], 9, False), (head[2], 9, False), (f"{title.upper()}   ({sub})" if sub else title.upper(), 11.5, True)] + ([(t["title"], 10.5, True)] if t.get("title") and t["title"].upper() != title.upper() else [])
        for r, (v, sz, bold) in enumerate(top, 1):
            ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=nc); c = ws.cell(r, 1); text(c, v); c.font = F(size=sz, bold=bold); c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.row_dimensions[r].height = 24 if r == 1 else 17
        r0 = len(top) + 1
        for i, (h, w, _k) in enumerate(hs, 1):
            c = ws.cell(r0, i); text(c, h); c.font = F(size=10, bold=True, color="FFFFFF"); c.fill = PatternFill("solid", fgColor="2B3D5C"); c.border = bx; c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            ws.column_dimensions[GL(i)].width = max(9, w / 5.2)
        ws.row_dimensions[r0].height = 30
        n = r0
        for row in t["rows"]:
            n += 1
            for i, v in enumerate(row, 1):
                k = hs[i - 1][2]; c = ws.cell(n, i); text(c, None if v == "" else v); c.border = bx; c.font = F(size=10)
                c.alignment = Alignment(vertical="center", wrap_text=k == "t", horizontal="center" if k in "cd" else "right" if k in "nr" else None)
                c.number_format = {"r": "#,##0.00", "n": "#,##0.###", "d": "dd-mm-yyyy"}.get(k, "@")
                if k == "n" and isinstance(v, (int, float)) and not v % 1:
                    c.number_format = "#,##0"
        if t.get("total") and t["rows"]:
            for i, v in enumerate(_rk_total(t), 1):
                c = ws.cell(n + 1, i); c.border = bx; c.font = F(size=10, bold=True); c.fill = PatternFill("solid", fgColor="E1E7F0")
                if isinstance(v, (int, float)):
                    c.value = f"=SUM({GL(i)}{r0 + 1}:{GL(i)}{n})"; c.number_format = "#,##0.00" if hs[i - 1][2] == "r" else "#,##0.###" if v % 1 else "#,##0"
                elif v:
                    text(c, v)
        ws.freeze_panes = f"A{r0 + 1}"; ws.page_setup.paperSize = 9; ws.page_setup.orientation = "landscape" if len(hs) > 7 else "portrait"
        ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0; ws.sheet_properties.pageSetUpPr.fitToPage = True; ws.print_title_rows = f"{r0}:{r0}"
        if t["rows"]:
            ws.auto_filter.ref = f"A{r0}:{GL(len(hs))}{n}"
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()

def rk_buttons(title, sub, tables, metrics=(), key="rk", xl=True):
    """PDF + Excel download button."""
    fn = re.sub(r"[\s\\/:*?\"<>|&%#.,()=]+", "_", f"{title}_{sub}").strip("_")[:90]; cs = st.columns(2) if xl else [st]
    a = (_rk_head(), title, sub, tables, tuple(metrics))
    try:
        cs[0].download_button("📄 PDF download karein", _rk_pdf(*a), file_name=fn + ".pdf", mime="application/pdf", type="primary", key=key + "_pdf", **_FULL)
    except Exception as e:
        cs[0].error(f"PDF nahi bani: {e}")
    if xl:
        cs[1].download_button("📥 Excel download karein", _rk_xlsx(*a), file_name=fn + ".xlsx", mime=_XL, key=key + "_xl", **_FULL)

def rk_show(title, sub, tables, metrics=(), key="rk"):
    """Report screen par + PDF / Excel button."""
    if metrics:
        for c, (n, v) in zip(st.columns(len(metrics)), metrics):
            c.metric(n, v if isinstance(v, str) else f"₹ {inr(v)}")
    rk_buttons(title, sub, tables, metrics, key)
    for i, t in enumerate(tables):
        if t.get("title"):
            st.markdown(f"**{t['title']}**")
        if not t["rows"]:
            st.info("Is samay mein koi entry nahi."); continue
        rows = t["rows"] + ([_rk_total(t)] if t.get("total") else [])
        st.dataframe(pd.DataFrame([[_rk_txt(v, h[2]) for v, h in zip(r, t["heads"])] for r in rows], columns=[h[0] for h in t["heads"]]), hide_index=True, key=f"{key}_{i}", **_FULL)

def rk_df_table(df, title="", total=True):
    """DataFrame se report table: number wale khaane = rakam."""
    hs = []
    for c in df.columns:
        num_ = pd.api.types.is_numeric_dtype(df[c]); ln = max([len(str(c))] + [min(len(_rk_txt(v, "r" if num_ else "t")), 34) for v in df[c]])
        hs.append((str(c), max(38, ln * 4.6), ("n" if pd.api.types.is_integer_dtype(df[c]) else "r") if num_ else "t"))
    return {"title": title, "nosum": ("Din",), "heads": hs, "rows": [[None if v is None or v != v else v.item() if hasattr(v, "item") else v for v in r] for r in df.itertuples(index=False)], "total": total and any(h[2] in "nr" for h in hs)}

def _rk_ft(r):
    return re.sub(r"[^a-z]", "", str(r.get("ftype") or "").lower())

def _rk_tot(r):
    return round(float(lr_total(r)), 2)

def _rk_got(r):
    """LR par mila paisa: advance; Paid LR = poora."""
    a = num(r.get("advance"))
    return max(a, _rk_tot(r)) if _rk_ft(r) in ("paid", "prepaid") else a

def _rk_goods(r):
    d = str(r.get("descr") or "").strip()
    return d or ", ".join(dict.fromkeys(str(i.get("descr") or "").strip() for i in r.get("items") or [] if str(i.get("descr") or "").strip()))

def _rk_pk(r):
    return sum(num(i.get("packages")) for i in r.get("items") or []) if r.get("items") else num(r.get("packages"))

def _rk_no(r):
    return [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", str(r.get("lr_no") or ""))]

def _rk_period(key, first="Is mahina", every=False):
    """(kab se, kab tak) - na bane to None"""
    today = dt.date.today(); fy0 = today.year - (today.month < 4)
    o = ["Is mahina", "Mahina chunein", "Financial year", "Apni dates"] + (["Shuru se aaj tak"] if every else [])
    m = st.radio("Kis samay ki report?", o, index=o.index(first), horizontal=True, key=key + "m")
    if m == "Is mahina":
        return today.replace(day=1), today
    if m == "Mahina chunein":
        ms = [dt.date(today.year + (today.month - 1 - k) // 12, (today.month - 1 - k) % 12 + 1, 1) for k in range(36)]
        a = st.selectbox("Mahina", ms, format_func=lambda x: x.strftime("%B %Y"), key=key + "mm")
        return a, dt.date(a.year + a.month // 12, a.month % 12 + 1, 1) - dt.timedelta(days=1)
    if m == "Financial year":
        y = st.selectbox("Financial year", [fy0 - k for k in range(5)], format_func=lambda y: f"{y}-{str(y + 1)[2:]}", key=key + "fy")
        return dt.date(y, 4, 1), dt.date(y + 1, 3, 31)
    if m == "Apni dates":
        c1, c2 = st.columns(2)
        a = c1.date_input("Kab se", value=today.replace(day=1), format="DD-MM-YYYY", key=key + "a"); z = c2.date_input("Kab tak", value=today, format="DD-MM-YYYY", key=key + "z")
        if z < a:
            st.error("'Kab tak' ki date 'Kab se' ke baad honi chahiye."); return None
        return a, z
    return dt.date(2000, 1, 1), dt.date(2100, 1, 1)

def _rk_sub(p):
    return "Shuru se aaj tak" if p[0].year == 2000 else f"{p[0]:%d-%m-%Y} se {p[1]:%d-%m-%Y}"

def _rk_iso(x):
    try:
        return dt.date.fromisoformat(str(x)[:10])
    except ValueError:
        return None

# ---------- LR list ----------
def _rk_nb(t):
    """Payment alag likha jaata hai, isliye LR list mein baaki nahi dikhate (sahi baaki: Ledger / Party baaki)."""
    if not True:
        return t
    ix = [i for i, h in enumerate(t["heads"]) if h[0] != "Baaki Rs"]
    return {**t, "heads": [("LR par mila Rs" if h[0] == "Mila Rs" else h[0], *h[1:]) for h in t["heads"] if h[0] != "Baaki Rs"], "rows": [[r[i] for i in ix] for r in t["rows"]]}

def rk_lr_table(rows, title="LR list"):
    return _rk_nb({"title": title, "total": True, "heads": [("Date", 54, "d"), ("LR No", 48, "t"), ("Consignor", 116, "t"), ("Consignee", 118, "t"), ("From", 62, "t"), ("To", 62, "t"), ("Truck", 66, "t"), ("Maal", 84, "t"), ("Pkgs", 34, "n"), ("Weight", 46, "t"),
            ("Bhada type", 42, "c"), ("Total Rs", 62, "r"), ("Mila Rs", 58, "r"), ("Baaki Rs", 62, "r")],
            "rows": [[_lr_date(r) or "", str(r["lr_no"]), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""), str(r.get("truck") or "").upper(), _rk_goods(r), _rk_pk(r), wtxt(r), str(r.get("ftype") or ""),
                      _rk_tot(r), _rk_got(r), round(_rk_tot(r) - _rk_got(r), 2)] for r in sorted(rows, key=lambda r: (_lr_date(r) or dt.date.max, _rk_no(r)))]})

def rk_lr_day(rows):
    by, bm = {}, {}
    for r in rows:
        d = _lr_date(r)
        if d:
            for g, k in ((by, d), (bm, d.replace(day=1))):
                x = g.setdefault(k, [0, 0.0, 0.0]); x[0] += 1; x[1] += _rk_tot(r); x[2] += _rk_got(r)
    H = lambda n, k: [(n, 90, k), ("LR", 50, "n"), ("Total Rs", 100, "r"), ("Mila Rs", 100, "r"), ("Baaki Rs", 100, "r")]
    f = lambda v: [v[0], round(v[1], 2), round(v[2], 2), round(v[1] - v[2], 2)]
    return [_rk_nb(t) for t in [{"title": "Month-wise", "total": True, "heads": H("Mahina", "t"), "rows": [[k.strftime("%B %Y")] + f(v) for k, v in sorted(bm.items())]},
            {"title": "Day-wise", "total": True, "heads": H("Date", "d"), "rows": [[k] + f(v) for k, v in sorted(by.items())]}]]

def rk_lr_pdf(rows, a, z, key="rklr"):
    """Purani LR report ke saath PDF button."""
    rk_buttons("LR Report", _rk_sub((a, z)), rk_lr_day(rows) + [rk_lr_table(rows)], (), key, xl=False)

def rk_reg_pdf(rows, period, key="rkreg"):
    rk_buttons("LR Register", period, [{"title": "", "heads": [("SN", 26, "n"), ("Date", 54, "d"), ("LR No", 56, "t"), ("Consignor", 150, "t"), ("Consignee", 150, "t"), ("From", 76, "t"), ("To", 76, "t"), ("Truck No", 74, "t")],
                "rows": [[i + 1, _rk_iso(r.get("date")) or str(r.get("date") or ""), str(r.get("lr_no", "")), r.get("consignor", ""), r.get("consignee", ""), r.get("frm", ""), r.get("to", ""), str(r.get("truck") or "").upper()] for i, r in enumerate(rows)]}], (), key, xl=False)

# ---------- Invoice report ----------
def _rk_calc(b):
    """(rakam GST ke bina, GST, GST kaun bharega, bill total)"""
    t = round(bill_total(b), 2); return t, 0.0, "", t

def _rk_blrs(r, b):
    return [str(x) for x in (b.get("lrs") or [y.get("lr_no") for y in b.get("rows") or b.get("lines") or [] if isinstance(y, dict)]) if str(x or "").strip()] or [str(r["lr_no"])]

def rk_invoice():
    st.subheader("🧾 Invoice Report")
    p = _rk_period("rki_")
    if not p:
        return
    rows = [(r, r["bill"], _rk_iso(r["bill"].get("inv_date")) or _lr_date(r)) for r in lr_all(True) if (r.get("bill") or {}).get("inv_no")]
    rows = sorted([x for x in rows if x[2] and p[0] <= x[2] <= p[1]], key=lambda x: (x[2], _rk_no({"lr_no": x[1]["inv_no"]})))
    ps = {}
    for _r, b, _d in rows:
        ps.setdefault(_pkey(b.get("buyer")), str(b.get("buyer") or "").strip())
    who = st.selectbox("Party", [""] + sorted(ps, key=lambda k: ps[k].lower()), key="rki_p", format_func=lambda k: ps.get(k, "Sabhi party"))
    if who:
        rows = [x for x in rows if _pkey(x[1].get("buyer")) == who]
    T, by, bm = [], {}, {}
    for r, b, d in rows:
        amt, gst, how, tot = _rk_calc(b); T.append([str(b["inv_no"]), d, str(b.get("buyer") or ""), str(b.get("buyer_gstin") or ""), ", ".join(_rk_blrs(r, b)), amt, gst, how, tot])
        for g, k in ((by, _pkey(b.get("buyer"))), (bm, d.replace(day=1))):
            x = g.setdefault(k, [0, 0.0, 0.0, 0.0]); x[0] += 1; x[1] += amt; x[2] += gst; x[3] += tot
    f = lambda v: [v[0]] + [round(y, 2) for y in v[1:]]
    H = [("Bill", 45, "n"), ("Rakam Rs", 90, "r"), ("GST Rs", 80, "r"), ("Bill Total Rs", 95, "r")]
    ts = [{"title": "Invoice list", "total": True, "heads": [("Invoice No", 66, "t"), ("Date", 54, "d"), ("Party (Bill to)", 150, "t"), ("GSTIN", 92, "t"), ("LR No", 96, "t"), ("Rakam Rs", 74, "r"), ("GST Rs", 62, "r"), ("GST", 58, "c"), ("Bill Total Rs", 78, "r")], "rows": T},
          {"title": "Party-wise", "total": True, "heads": [("Party", 220, "t")] + H, "rows": [[ps[k]] + f(v) for k, v in sorted(by.items(), key=lambda x: -x[1][3])]},
          {"title": "Month-wise", "total": True, "heads": [("Mahina", 220, "t")] + H, "rows": [[k.strftime("%B %Y")] + f(v) for k, v in sorted(bm.items())]}]
    rk_show("Invoice Report" + (f" - {ps[who]}" if who else ""), _rk_sub(p), ts if T else ts[:1], (("Kul bill", str(len(T))), ("Rakam (bina GST)", round(sum(x[5] for x in T), 2)), ("GST", round(sum(x[6] for x in T), 2)), ("Bill Total", round(sum(x[8] for x in T), 2))), "rki")
    if any(str(x[7]).startswith("RCM") for x in T):
        st.caption("RCM wala GST party khud bharti hai, isliye wo Bill Total mein nahi juda.")

# ---------- Truck-wise ----------
def _rk_trucks(r):
    """{key: naam}"""
    return {re.sub(r"[^A-Z0-9]", "", str(x).upper()): str(x).strip().upper() for x in [r.get("truck")] if re.sub(r"[^A-Z0-9]", "", str(x).upper())}

def rk_truck():
    st.subheader("🚛 Truck-wise Report")
    p = _rk_period("rkt_")
    if not p:
        return
    rows = [r for r in lr_all() if _lr_date(r) and p[0] <= _lr_date(r) <= p[1]]; g, nm = {}, {}
    for r in rows:
        for k, n in (_rk_trucks(r) or {"": "(truck nahi likha)"}).items():
            nm.setdefault(k, n); g.setdefault(k, []).append(r)
    tk = st.selectbox("Truck", ["*"] + sorted(k for k in g if k), key="rkt_t", format_func=lambda k: "Sabhi truck" if k == "*" else nm.get(k, k))
    if tk != "*" and tk in g:
        L = g[tk]; t = rk_lr_table(L, "")
        rk_show(f"Truck Report - {nm[tk]}", _rk_sub(p), [t], (("LR", str(len(L))), ("Total", round(sum(map(_rk_tot, L)), 2)), ("LR par mila", round(sum(map(_rk_got, L)), 2))), "rkt1"); return
    T = [[nm[k], len(v), _rk_pk_sum(v), ", ".join(dict.fromkeys(str(r.get("to") or "").strip() for r in v if r.get("to"))), max(map(_lr_date, v)), round(sum(map(_rk_tot, v)), 2), round(sum(map(_rk_got, v)), 2), round(sum(_rk_tot(r) - _rk_got(r) for r in v), 2)] for k, v in sorted(g.items(), key=lambda x: (x[0] == "", x[0]))]
    rk_show("Truck-wise Report", _rk_sub(p), [_rk_nb({"title": "", "sheet": "Truck-wise", "total": True, "heads": [("Truck", 84, "t"), ("LR", 34, "n"), ("Pkgs", 44, "n"), ("Kahan gaya", 170, "t"), ("Aakhri LR", 56, "d"), ("Total Rs", 74, "r"), ("Mila Rs", 74, "r"), ("Baaki Rs", 74, "r")], "rows": T})],
            (("Truck", str(len([k for k in g if k]))), ("LR", str(len(rows))), ("Total", round(sum(map(_rk_tot, rows)), 2))), "rkt")

def _rk_pk_sum(v):
    return round(sum(map(_rk_pk, v)), 2)

# ---------- Reports page ----------
def rep_center():
    R = {"📄 LR Report (day / month / LR list)": reports_page, "🧾 Invoice Report": rk_invoice, "🚛 Truck-wise Report": rk_truck}
    if not BILL_ON:
        R.pop("🧾 Invoice Report")
    w = st.selectbox("📑 Kaunsi report chahiye?", list(R), key="rk_which") if len(R) > 1 else list(R)[0]
    st.caption("Party Ledger, Outstanding aur Payment Report '💰 Outstanding' mein PDF + Excel ke saath hain.")
    R[w]()

MENU = ["Naya LR", "Saved LR", "🧾 Bill", "🗂️ Saved Bills", "📇 Party List", "📒 LR Register", "💰 Outstanding", "📊 Reports", "Company Details", "💾 Backup", "🔐 Password"]
if not BILL_ON:
    MENU = [m for m in MENU if m not in ("🧾 Bill", "🗂️ Saved Bills")]
if st.session_state.get("page") not in MENU:
    st.session_state["page"] = "Naya LR"
if st.session_state.get("_open_bill_next"):
    open_bill_cb(st.session_state.pop("_open_bill_next"))
page = st.radio("Menu", MENU, horizontal=True, key="page", label_visibility="collapsed")
if page not in ("Naya LR", "🧾 Bill", "Company Details", "💾 Backup", "🔐 Password", "🚚 Challan", "Subscription"):   # list wale page chaude, taaki Edit / Delete dikhe
    st.markdown("<style>[data-testid='stMainBlockContainer'], .block-container {max-width: 1500px !important;}</style>", unsafe_allow_html=True)
if page != "📒 LR Register":
    st.session_state["rg_edit"] = None      # adhura badlav agli nayi entry par na lage
if page != "💰 Outstanding":
    st.session_state["py_edit"] = None
_del_msg()   # kisi bhi page par delete ka jawab

if page == "💾 Backup":
    backup_page()

if page == "🔐 Password":
    st.subheader("Password badlein")
    with st.form("pw_change", clear_on_submit=True):
        old = st.text_input("Purana password", type="password")
        n1 = st.text_input("Naya password", type="password")
        n2 = st.text_input("Naya password dobara", type="password")
        if st.form_submit_button("💾 Password badlein", type="primary", use_container_width=True):
            try:
                if not pw_check(old, pw_get()):
                    st.error("Purana password galat hai.")
                elif len(n1) < 4:
                    st.error("Naya password kam se kam 4 akshar ka rakhein.")
                elif n1 != n2:
                    st.error("Naye dono password ek jaise nahi hain.")
                else:
                    pw_set(n1)
                    st.success("Password badal gaya. Agli baar naya password daalein.")
            except Exception as e:
                st.error(f"Password nahi badla: {e}")
    st.caption("Password bhool jaayein to Streamlit Secrets mein MASTER_PASSWORD = \"koi password\" daalkar usse khol sakte hain, phir yahan naya password rakh dein.")
    st.divider()
    if st.button("🚪 Logout", use_container_width=True):
        st.session_state["auth"] = False
        st.rerun()

if page == "🧾 Bill" and BILL_ON:
    bill_page()
else:   # Bill page chhodne par Streamlit uske boxes mita deta hai - wapas aane par saved bill se dobara bharo
    st.session_state["b_for"] = None

if page == "📇 Party List":
    party_page()


if page == "🗂️ Saved Bills" and BILL_ON:
    saved_bills_page()

if page == "📒 LR Register":
    register_page()

if page == "💰 Outstanding":
    outstanding_page()

if page == "📊 Reports":
    rep_center()


if page == "Naya LR":
    if st.session_state.get("edit_lr"):
        st.info(f"✏️ Edit mode: LR {st.session_state['edit_lr']} - badlav karke PDF download karein, LR apne aap update ho jaayega.")
    st.radio("LR ki bhasha", ["English", "हिन्दी (Devanagari)"], key="f_lang", horizontal=True,
             help="हिन्दी chunne par bola hua naam, jagah, maal Hindi (Devanagari) mein bharega aur PDF mein Hindi chhapega. "
                  "Haath se bhi Hindi type kar sakte hain (mobile par Hindi keyboard / Google Indic keyboard se).")
    _g = st.session_state.get("audio_gen", 0)
    st.audio_input("🎤 Mic dabake bolein, phir rok dein", key=f"mic_{_g}")
    st.file_uploader("📁 Ya voice file upload karein (WhatsApp voice note, mp3, m4a, wav, ogg, opus)",
                     type=["wav", "mp3", "m4a", "aac", "ogg", "opus", "oga", "flac"], key=f"upl_{_g}")
    st.text_area("Ya yahan type karein / bola hua text edit karein", key="spoken", height=80)
    st.button("🤖 Form bharein", type="primary", use_container_width=True, on_click=do_fill)
    if "msg" in st.session_state:
        kind, txt = st.session_state.pop("msg")
        _ = getattr(st, kind)(txt)

    st.subheader("LR Form")
    plist = parties()
    c1, c2 = st.columns(2)
    c1.text_input("Consignment Note No. (LR No.)", key="f_lr_no")
    c2.date_input("Date", key="f_date", format="DD-MM-YYYY")
    _no = _norm_no(st.session_state["f_lr_no"])
    if _no and _no in lr_numbers() and _norm_no(st.session_state.get("edit_lr")) != _no:
        st.warning(f"⚠️ LR {st.session_state['f_lr_no'].strip()} pehle se ban chuki hai! Naya LR number daalein, "
                   "ya purani LR badalni ho to 'Saved LR' se Edit karein.")
    st.session_state["_pb_full"] = True
    _party_block()
    st.session_state["_pb_full"] = False
    c1, c2, c3 = st.columns(3)
    c1.text_input("Truck No.", key="f_truck"); c2.text_input("Driver ka naam", key="f_driver_name")
    c3.text_input("Driver Mobile No.", key="f_driver_mobile")
    st.markdown("**Items** (Packages · Method of Packing · Description · Weight sirf pehli line mein)")
    _wtext, _wunit = parse_wt(st.session_state["f_weight"])
    for i in range(int(st.session_state["n_items"])):
        a, b, c, w1, w2 = st.columns([1, 1.6, 3, 1.5, 1.1])
        hide = "visible" if i == 0 else "collapsed"
        a.text_input("Packages", key=f"f_ipk_{i}", label_visibility=hide, placeholder="Pkgs")
        b.text_input("Method of Packing", key=f"f_ipack_{i}", label_visibility=hide, placeholder="Packing")
        c.text_input("Description (said to contain)", key=f"f_idesc_{i}", label_visibility=hide, placeholder="Description")
        if i == 0:   # Actual / Charged weight sirf pehle item ke saath; 2nd, 3rd item mein khaali
            w1.text_input("Weight Actual", key="f_weight", placeholder="24 MT / 500 KG / Fixed", on_change=_lr_rate_cb,
                          help="Unit saath mein likhein: 24 MT, 500 KG ya Fixed. Sirf number likha to KG maana jaayega.")
            w2.text_input("Weight Charged", value=wtxt({"weight": _wtext, "wunit": _wunit}, "cweight"), disabled=True,
                          help="Apne aap bharta hai: MT, KG ya FIXED")
    i1, i2 = st.columns(2)
    i1.button("➕ Item jodein", use_container_width=True, on_click=add_item, disabled=st.session_state["n_items"] >= MAXI)
    i2.button("➖ Aakhri item hatayein", use_container_width=True, on_click=del_item, disabled=st.session_state["n_items"] <= 1)
    c1, c2, c3 = st.columns(3)
    c1.selectbox("Freight: To pay / TBB / Paid", ["TBB", "To Pay", "Paid"], key="f_ftype")
    r1, r2 = c2.columns([1.2, 1])
    r1.text_input("Rate Rs.", key="f_rate", on_change=_lr_rate_cb, placeholder="jaise 2500",
                  help="Rate daalte hi Freight apne aap: Weight x Rate. Freight haath se bhi badal sakte hain.")
    r2.selectbox("Rate kis par", list(RATE_UNITS), key="f_runit", format_func=RATE_UNITS.get, on_change=_lr_rate_cb)
    c3.text_input("Freight Rs.", key="f_freight")
    if num(st.session_state.get("f_rate")):
        st.caption(f"Freight = {st.session_state.get('f_weight') or '?'} x Rs {st.session_state['f_rate']} "
                   f"{RATE_UNITS.get(st.session_state.get('f_runit'), '').lower()}")
    c1, c2, c3 = st.columns(3)
    c1.text_input("St. Charges", key="f_stch"); c2.text_input("Gen. Charges", key="f_gench"); c3.text_input("Advance", key="f_advance")
    tot = sum(num(st.session_state["f_" + k]) for k in ("freight", "stch", "gench"))
    st.write(f"**TOTAL: Rs {tot:g}  |  BALANCE (advance ke baad): Rs {tot - num(st.session_state['f_advance']):g}**")
    c1, c2, c3 = st.columns(3)
    c1.text_input("Invoice No. (comma se alag)", key="f_invoice"); c2.text_input("Value", key="f_value", placeholder="jaise As per bill")
    c3.text_input("E-Way Bill No.", key="f_ewaybill")
    with st.expander("🛡️ Insurance (LR ke INSURANCE box mein chhapta hai)"):
        st.radio("Customer ne kaha", INS_OPTS, key="f_insured", horizontal=True,
                 format_func=lambda x: {"": "Kuch nahi", "Not Insured": "Insure nahi kiya", "Insured": "Insure kiya hai"}[x])
        e1, e2 = st.columns(2)
        e1.text_input("Company", key="f_ins_company"); e2.text_input("Policy No.", key="f_ins_policy")
        e1.text_input("Policy Date", key="f_ins_date"); e2.text_input("Risk", key="f_ins_risk")
    c1, c2 = st.columns(2)
    c1.radio("Service Tax kaun dega (LR par gol ghera lagega)", GST_PAYERS, key="f_gst_payer", horizontal=True)
    with c2:
        copy_choice("ncopy_new")

    if has_sign():
        st.checkbox("✍️ Seal + signature lagayein", value=True, key="f_sign")
    else:
        st.caption("Seal/signature abhi nahi hai - 'Company Details' mein upload karein to LR aur bill par lagega.")
    d = {k: (st.session_state.get("f_" + k) or "") for k in KEYS}
    d["items"] = get_items(st.session_state)
    d["packages"], d["packing"], d["descr"] = items_summary(d["items"])
    d["sign"] = bool(st.session_state.get("f_sign", True)) and has_sign()
    d["weight"], d["wunit"] = parse_wt(st.session_state["f_weight"])
    d["cweight"] = ""; d["cunit"] = d["wunit"]
    d["ftype"] = st.session_state["f_ftype"]; d["date"] = str(st.session_state["f_date"])
    d["gst_payer"] = st.session_state["f_gst_payer"]; d["insured"] = st.session_state.get("f_insured", "")
    d["copies"] = lr_copy_list(); d["runit"] = st.session_state.get("f_runit", "MT")
    d["consignor_gst"] = str(st.session_state["f_cnor_gst"]).strip().upper()
    d["consignee_gst"] = str(st.session_state["f_cnee_gst"]).strip().upper()
    pdf = make_pdf(d)
    fname = pdf_name(d)
    wa_to = cfg("WA_TO")
    if wa_ready() and wa_number(wa_to):
        st.checkbox(f"📲 PDF download karte hi WhatsApp par {wa_number(wa_to)} ko bhejein", value=True, key="f_wa")
    send = wa_ready() and wa_number(wa_to) and st.session_state.get("f_wa", True)
    problem = lr_save_problem(d)
    editing = st.session_state.get("edit_lr")
    b1, b2, b3 = st.columns([2, 1.4, 1])
    if problem:   # save nahi ho sakta to PDF bhi nahi - taaki bina save LR na nikle
        b1.button("💾 Save + 📄 PDF", use_container_width=True, type="primary", disabled=True, key="lr_dl_off")
        b2.button("💾 Save + 🖨️ Print", use_container_width=True, disabled=True, key="lr_pr_off")
        st.error("⚠️ " + problem)
    else:
        lab = ("💾 Update" if editing else "💾 Save") + " + 📄 PDF" + (" + WhatsApp" if send else "")
        if send:
            summary = f"{d['lr_no']} | {d['frm']} se {d['to']} | {d['consignor']}"[:200]
            caption = f"LR No: {d['lr_no']}\n{d['frm']} to {d['to']}\nConsignor: {d['consignor']}\nConsignee: {d['consignee']}\nTruck: {d['truck']}\nDriver: {d.get('driver_name', '')} {d.get('driver_mobile', '')}\nGoods: {d['packages']} {d['packing']} {d['descr']}"
            b1.button(lab, use_container_width=True, type="primary", key='dfr3090', on_click=_defer_cb, args=('dfr3090',))
            _run_defer('dfr3090', dl_cb, (d, pdf, fname, wa_to, caption, summary), dl=(pdf, fname))
        else:
            b1.button(lab, use_container_width=True, type="primary", key='dfr3093', on_click=_defer_cb, args=('dfr3093',))
            _run_defer('dfr3093', dl_cb, (d,), dl=(pdf, fname))
        b2.button(("💾 Update" if editing else "💾 Save") + " + 🖨️ Print", use_container_width=True, key='dfr3095', on_click=_defer_cb, args=('dfr3095',))
        _run_defer('dfr3095', save_print_cb, (d,))
    try:
        b3.download_button("🔳 QR", qr_png(lr_qr_payload(d)), file_name=f"{d['lr_no']}_QR.png", mime="image/png", use_container_width=True)
    except Exception as e:
        b3.caption(f"QR nahi bana: {e}")
    if not problem and lr_saved_same(d):   # saved LR hi print hota hai
        ap = st.session_state.pop("autoprint", None)
        print_button(pdf, "🖨️ LR Print karein (saved ✅)", "plr", auto=ap == ("lr", str(d.get("lr_no", "")).strip()))
    elif not problem:
        st.caption("PDF ya Print ke liye upar ka button dabayein - LR pehle save hoga, phir PDF/Print.")
    if not send and not wa_ready():
        st.caption("WhatsApp par apne aap bhejne ke liye secrets mein WA_TOKEN aur WA_PHONE_ID daalein.")
    if "msg2" in st.session_state:
        kind, txt = st.session_state.pop("msg2")
        _ = getattr(st, kind)(txt)
    if BILL_ON:
        st.button("🧾 Is LR ka Bill banayein", use_container_width=True, key='dfr3111', on_click=_defer_cb, args=('dfr3111',))
        _run_defer('dfr3111', bill_from_form_cb, (d,))
    st.button("➕ Naya LR (form saaf)", use_container_width=True, on_click=reset_form)


def _lr_table(df, acts):
    """List: line par click karke LR chunein; aakhri mein Edit / Delete."""
    st.caption("👇 List mein kisi bhi LR ki line par click karein, neeche uske Edit / Bill / Print button aa jayenge.")
    return sel_table(df, acts, "lr_table")


def _lr_pick_ui(shown, sel):
    """List click ya LR number se ek LR chunein; kuch na chuna ho to None."""
    _click_wins(sel, "lr_jump", "_lr_last")
    j1, _j2 = st.columns([3, 1])
    jn = j1.text_input("Ya LR number likhein", key="lr_jump", placeholder="LR number").strip().upper()
    if jn:
        hit = [i for i, r in enumerate(shown) if str(r.get("lr_no", "")).strip().upper() == jn]
        if hit:
            pick = hit[0]
        else:
            j1.caption("Ye LR number list mein nahi mila.")
            return None
    elif sel and sel[0] < len(shown):
        pick = sel[0]
    else:
        st.info("Upar list mein LR par click karein (ya LR number likhein).")
        return None
    r_ = shown[pick]
    st.markdown(f"**Chuna gaya LR: {r_.get('lr_no', '')}** | {r_.get('date', '')} | {r_.get('consignor', '')} ➜ {r_.get('consignee', '')}")
    return pick


if page == "Saved LR":
    st.caption("Storage: " + storage_mode())
    try:
        rows = lr_all()
    except Exception as e:
        rows = []
        st.error(f"Saved LR nahi mil paye: {e}")
    if not rows:
        st.info("Abhi koi LR save nahi hua. PDF download karte hi LR apne aap save ho jaata hai.")
    else:
        q = st.text_input("🔎 Khojein (LR number, party, truck, city...)", key="lr_q").strip().lower()
        def _line(r):
            return " ".join(str(r.get(k, "")) for k in ("lr_no", "consignor", "consignee", "frm", "to", "truck", "invoice", "ewaybill", "driver_name", "driver_mobile")).lower()
        shown = [r for r in rows if q in _line(r)] if q else rows
        def _dd(x):
            try:
                return dt.date.fromisoformat(str(x)).strftime("%d-%m-%Y")
            except ValueError:
                return str(x)
        df = pd.DataFrame([{"LR No": r["lr_no"], "Date": _dd(r["date"]), "Consignor": r["consignor"], "Consignee": r["consignee"],
                            "From": r["frm"], "To": r["to"], "Truck": r["truck"], "Driver": r.get("driver_name", ""),
                            "Driver Mob.": r.get("driver_mobile", ""), "Weight": wtxt(r), "Freight": r["freight"],
                            "Total": f"{lr_total(r):g}", "Advance": r["advance"], "Invoice": r["invoice"], "E-Way Bill": r.get("ewaybill", ""),
                            "Bill No": (r.get("bill") or {}).get("inv_no", "")} for r in shown])
        if not BILL_ON:
            df = df.drop(columns=["Bill No"])
        _sel_rows = _lr_table(df, [A_lr(r) for r in shown])
        if shown:
            copy_choice("ncopy_saved")
            _lr_by = {x["lr_no"]: x for x in shown}
            _lr_opts = list(_lr_by)
            idx = _lr_pick_ui(shown, _sel_rows)
            if idx is not None:
                e1, e2 = st.columns(2)
                e1.button("✏️ Ye LR edit karein / PDF dobara banayein", type="primary", use_container_width=True,
                          on_click=edit_lr_cb, args=(shown[idx],))
                if BILL_ON:
                    e2.button("🧾 Bill dekhein" if shown[idx].get("bill") else "🧾 Is LR ka Bill banayein", use_container_width=True,
                              on_click=open_bill_cb, args=(shown[idx]["lr_no"],))
                delete_ui("lr", shown[idx]["lr_no"], f"LR {shown[idx]['lr_no']}")
                p1, p2 = st.columns(2)
                with p1:
                    try:
                        print_button(make_pdf(shown[idx]), f"🖨️ LR {shown[idx]['lr_no']} Print", "slr")
                    except Exception as e:
                        st.caption(f"LR print nahi bana: {e}")
                with p2:
                    if BILL_ON and shown[idx].get("bill"):
                        try:
                            print_button(make_bill_pdf(shown[idx], shown[idx]["bill"]), f"🖨️ Bill {shown[idx]['bill'].get('inv_no', '')} Print", "sbill")
                        except Exception as e:
                            st.caption(f"Bill print nahi bana: {e}")
        else:
            st.warning("Koi LR nahi mila.")
        st.download_button("⬇️ Excel/CSV", df.to_csv(index=False).encode("utf-8-sig"), "lr_list.csv", "text/csv")

if page == "Company Details":
    st.caption("Ye details LR ke PDF mein upar chhapti hain. Badalkar Save karein.")
    FIELDS = [("COMPANY_NAME", "Company ka naam", ""), ("TAGLINE", "Tagline (naam ke neeche)", ""),
              ("TOP_LINE", "Sabse upar ki line (jaise JAI MATA DI)", ""),
              ("COMPANY_ADDRESS", "Poora address", ""), ("PAN", "PAN No.", ""),
              ("GSTIN", "GSTIN (LR aur bill par chhapta hai; khaali = nahi chhapega)", ""),
              ("MOBILES", "Mobile numbers (comma se alag, max 2)", ""), ("EMAIL", "Email (LR par)", ""), ("BILL_EMAIL", "Email (Bill par)", ""),
              ("JURISDICTION", "Jurisdiction (jaise Raipur)", ""),
              ("BANK_NAME", "Bank ka naam (khaali = nahi chhapega)", ""), ("BANK_BRANCH", "Bank branch", ""), ("BANK_AC", "Bank A/c No.", ""), ("BANK_IFSC", "IFSC Code", ""),
              ("APP_URL", "App ka online link (QR scan par LR isi se khulega, jaise https://xxxx.streamlit.app)", ""),
              ("LR_PREFIX", "LR number ka prefix (khaali = sirf number, jaise 4990)", ""),
              ("LR_START", "Agla LR number kahan se shuru ho (jaise 4991)", "1"),
              ("WA_TO", "WhatsApp number jis par LR PDF jaana hai (country code ke saath)", ""),
              ("BILL_PREFIX", "Bill number ka prefix (khaali = sirf number, jaise 3863)", ""),
              ("BILL_START", "Agla bill number kahan se shuru ho (jaise 3864)", "1")]
    if not BILL_ON:
        FIELDS = [f for f in FIELDS if f[0] not in ("BILL_PREFIX", "BILL_START")]
    with st.form("company"):
        vals = {k: st.text_input(lab, value=cfg(k, dflt), key="cfg_" + k) for k, lab, dflt in FIELDS}
        vals["PAPER_TINT"] = "1" if st.checkbox("LR ko gulabi (pink) aur Bill ko peela kaagaz jaisa rang dein (printer ki syahi zyada lagegi)",
                                                value=tint_on(), key="cfg_PAPER_TINT") else "0"
        logo = st.file_uploader("Logo (png/jpg) - LR ke upar-baayen kone mein lagega", type=["png", "jpg", "jpeg"])
        seal_up = st.file_uploader("Seal + signature (mohar ki photo, png/jpg) - LR aur bill ke neeche lagegi", type=["png", "jpg", "jpeg"])
        sign_up = st.file_uploader("Sirf signature (png/jpg) - tab lagega jab seal na ho", type=["png", "jpg", "jpeg"])
        if st.form_submit_button("💾 Save Company Details", use_container_width=True):
            with db() as c:
                for k, v in vals.items():
                    c.execute("insert or replace into settings values(?,?)", (k, v.strip()))
            try:
                if logo is not None:
                    open(LOGO, "wb").write(prep_png(logo.getvalue(), max_w=420))
                    if os.path.exists(LOGO_BILL):   # naya logo bill par bhi wahi lage
                        os.remove(LOGO_BILL)
                if sign_up is not None:
                    open(SIGN, "wb").write(prep_png(sign_up.getvalue(), ink=(20, 50, 200), max_w=700))
                if seal_up is not None:
                    open(SEAL, "wb").write(prep_png(seal_up.getvalue(), ink=(20, 40, 160), max_w=1200))
            except Exception as e:
                st.error(f"Image process nahi hui: {e}")
            st.success("Save ho gaya. Ab se PDF mein ye details aayengi.")
    cc1, cc2 = st.columns(2)
    if os.path.exists(LOGO):
        cc1.image(LOGO, width=90, caption="Current logo")
    if os.path.exists(SEAL):
        cc2.image(SEAL, width=200, caption="Current seal + signature")
        if cc2.button("🗑️ Seal hatayein"):
            os.remove(SEAL); st.rerun()
    elif os.path.exists(SIGN):
        cc2.image(SIGN, width=140, caption="Current signature")
        if cc2.button("🗑️ Signature hatayein"):
            os.remove(SIGN); st.rerun()

st.session_state.pop("_defer", None)   # na chala ho to agli baar mat chalao
