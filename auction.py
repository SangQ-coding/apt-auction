# -*- coding: utf-8 -*-
"""
서울·경기남부 아파트 경매 물건 조회기 (개인용)

- 법원경매정보(courtauction.go.kr)에서 서울 5개 지방법원과
  수원지방법원(본원·성남·여주·평택·안산·안양지원)의 아파트 물건을 가져옵니다.
- 사이트에 부담을 주지 않도록 요청 사이에 쉬고, 6시간마다만 자동 갱신합니다.
- 실행하면 http://localhost:8765 에서 목록과 지도를 볼 수 있습니다.

Python 기본 기능만 사용하므로 추가 설치가 필요 없습니다.
"""
import datetime as dt
import http.cookiejar
import http.server
import json
import math
import os
import re
import socketserver
import sys
import threading
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(HERE, "data.json")
PORT = 8765

BASE = "https://www.courtauction.go.kr"
SEARCH_URL = BASE + "/pgj/pgjsearch/searchControllerMain.on"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"

COURTS = [
    ("B000210", "서울중앙지방법원", "서울"),
    ("B000211", "서울동부지방법원", "서울"),
    ("B000215", "서울서부지방법원", "서울"),
    ("B000212", "서울남부지방법원", "서울"),
    ("B000213", "서울북부지방법원", "서울"),
    ("B000250", "수원지방법원", "경기남부"),
    ("B000251", "성남지원", "경기남부"),
    ("B000252", "여주지원", "경기남부"),
    ("B000253", "평택지원", "경기남부"),
    ("B250826", "안산지원", "경기남부"),
    ("B000254", "안양지원", "경기남부"),
]

DAYS_AHEAD = 60            # 오늘부터 며칠 뒤 매각기일까지 가져올지
PAGE_SIZE = 50
REQUEST_PAUSE = 1.5        # 요청 사이 쉬는 시간(초)
AUTO_REFRESH_HOURS = 6     # 자동 갱신 주기
MIN_MANUAL_GAP_MIN = 30    # 수동 갱신 최소 간격(분)

state = {"running": False, "last_error": None, "progress": ""}
lock = threading.Lock()


# ---------------------------------------------------------------- 좌표 변환
# 법원 사이트 좌표는 KATEC(베셀 타원체 TM) → 지도용 WGS84 위경도로 바꿉니다.
def katec_to_wgs84(x, y):
    a, f = 6377397.155, 1 / 299.1528128
    e2 = 2 * f - f * f
    k0, lat0, lon0, x0, y0 = 0.9999, math.radians(38), math.radians(128), 400000.0, 600000.0

    def M(phi):
        return a * ((1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256) * phi
                    - (3 * e2 / 8 + 3 * e2**2 / 32 + 45 * e2**3 / 1024) * math.sin(2 * phi)
                    + (15 * e2**2 / 256 + 45 * e2**3 / 1024) * math.sin(4 * phi)
                    - (35 * e2**3 / 3072) * math.sin(6 * phi))

    ep2 = e2 / (1 - e2)
    m = M(lat0) + (y - y0) / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
            + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
            + (151 * e1**3 / 96) * math.sin(6 * mu)
            + (1097 * e1**4 / 512) * math.sin(8 * mu))
    c1 = ep2 * math.cos(phi1) ** 2
    t1 = math.tan(phi1) ** 2
    n1 = a / math.sqrt(1 - e2 * math.sin(phi1) ** 2)
    r1 = a * (1 - e2) / (1 - e2 * math.sin(phi1) ** 2) ** 1.5
    d = (x - x0) / (n1 * k0)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (
        d**2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ep2 - 3 * c1**2) * d**6 / 720)
    lon = lon0 + (d - (1 + 2 * t1 + c1) * d**3 / 6
                  + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ep2 + 24 * t1**2) * d**5 / 120) / math.cos(phi1)

    # 베셀 → WGS84 (3변수 변환)
    def to_xyz(lat, lon, a, e2):
        n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        return (n * math.cos(lat) * math.cos(lon), n * math.cos(lat) * math.sin(lon), n * (1 - e2) * math.sin(lat))

    X, Y, Z = to_xyz(lat, lon, a, e2)
    X, Y, Z = X - 146.43, Y + 507.89, Z + 681.46
    aw, fw = 6378137.0, 1 / 298.257223563
    e2w = 2 * fw - fw * fw
    p = math.hypot(X, Y)
    lat_w = math.atan2(Z, p * (1 - e2w))
    for _ in range(6):
        n = aw / math.sqrt(1 - e2w * math.sin(lat_w) ** 2)
        lat_w = math.atan2(Z + e2w * n * math.sin(lat_w), p)
    return round(math.degrees(lat_w), 6), round(math.degrees(math.atan2(Y, X)), 6)


# ---------------------------------------------------------------- 수집
def make_opener():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.open(urllib.request.Request(BASE + "/pgj/index.on",
                                   headers={"User-Agent": UA, "Accept": "text/html", "Accept-Language": "ko-KR"}),
            timeout=30).read()
    return op


def search_body(court_code, page, start, end):
    return {
        "dma_pageInfo": {"pageNo": page, "pageSize": PAGE_SIZE, "bfPageNo": "", "startRowNo": 1,
                         "totalCnt": "", "totalYn": "Y", "groupTotalCount": ""},
        "dma_srchGdsDtlSrchInfo": {
            "rletDspslSpcCondCd": "", "bidDvsCd": "000331", "mvprpRletDvsCd": "00031R",
            "cortAuctnSrchCondCd": "0004601", "rprsAdongSdCd": "", "rprsAdongSggCd": "", "rprsAdongEmdCd": "",
            "rdnmSdCd": "", "rdnmSggCd": "", "rdnmNo": "", "mvprpDspslPlcAdongSdCd": "",
            "mvprpDspslPlcAdongSggCd": "", "mvprpDspslPlcAdongEmdCd": "", "rdDspslPlcAdongSdCd": "",
            "rdDspslPlcAdongSggCd": "", "rdDspslPlcAdongEmdCd": "", "cortOfcCd": court_code, "jdbnCd": "",
            "execrOfcDvsCd": "", "lclDspslGdsLstUsgCd": "20000", "mclDspslGdsLstUsgCd": "20100",
            "sclDspslGdsLstUsgCd": "20104", "cortAuctnMbrsId": "", "aeeEvlAmtMin": "", "aeeEvlAmtMax": "",
            "lwsDspslPrcRateMin": "", "lwsDspslPrcRateMax": "", "flbdNcntMin": "", "flbdNcntMax": "",
            "objctArDtsMin": "", "objctArDtsMax": "", "mvprpArtclKndCd": "", "mvprpArtclNm": "",
            "mvprpAtchmPlcTypCd": "", "notifyLoc": "off", "lafjOrderBy": "", "pgmId": "PGJ151F01", "csNo": "",
            "cortStDvs": "1", "statNum": 1, "bidBgngYmd": start, "bidEndYmd": end, "dspslDxdyYmd": "",
            "fstDspslHm": "", "scndDspslHm": "", "thrdDspslHm": "", "fothDspslHm": "", "dspslPlcNm": "",
            "lwsDspslPrcMin": "", "lwsDspslPrcMax": "", "grbxTypCd": "", "gdsVendNm": "", "fuelKndCd": "",
            "carMdyrMax": "", "carMdyrMin": "", "carMdlNm": "", "sideDvsCd": "",
        },
    }


def post(op, body):
    req = urllib.request.Request(SEARCH_URL, data=json.dumps(body).encode("utf-8"), headers={
        "User-Agent": UA, "Content-Type": "application/json;charset=UTF-8", "Accept": "application/json",
        "Referer": BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ151F00.xml"})
    return json.loads(op.open(req, timeout=30).read())


def to_int(v):
    try:
        return int(str(v).strip() or 0)
    except ValueError:
        return 0


def convert(row, region):
    gam, minp = to_int(row.get("gamevalAmt")), to_int(row.get("minmaePrice"))
    lat = lng = None
    x, y = to_int(row.get("xCordi")), to_int(row.get("yCordi"))
    if x and y:
        try:
            lat, lng = katec_to_wgs84(x, y)
        except Exception:
            pass
    hh = str(row.get("maeHh1") or "")
    # 전용면적: 건물 정보(예: "철근콘크리트조 84.77㎡")에서 읽고, 없으면 사이트의 최소면적 사용
    m = re.search(r"([\d.]+)\s*㎡", row.get("pjbBuldList") or "")
    area = round(float(m.group(1)), 2) if m else to_int(row.get("minArea"))
    return {
        "id": f'{row.get("boCd")}-{row.get("saNo")}-{row.get("maemulSer")}',
        "caseNo": row.get("srnSaNo"),
        "itemNo": row.get("maemulSer"),
        "court": row.get("jiwonNm"),
        "dept": row.get("jpDeptNm"),
        "tel": row.get("tel"),
        "region": region,
        "sigu": row.get("hjguSigu"),
        "dong": row.get("hjguDong"),
        "address": (row.get("printSt") or "").strip(),
        "building": row.get("buldNm") or "",
        "area": area,
        "usage": row.get("dspslUsgNm") or "",
        "appraisal": gam,
        "minPrice": minp,
        "rate": round(minp / gam * 100) if gam else None,
        "failCount": to_int(row.get("yuchalCnt")),
        "saleDate": row.get("maeGiil"),
        "saleTime": f"{hh[:2]}:{hh[2:]}" if len(hh) == 4 else "",
        "place": row.get("maePlace"),
        "note": (row.get("mulBigo") or "").strip(),
        "views": to_int(row.get("inqCnt")),
        "lat": lat, "lng": lng,
    }


def collect():
    with lock:
        if state["running"]:
            return
        state["running"] = True
    try:
        state["last_error"] = None
        today = dt.date.today()
        start, end = today.strftime("%Y%m%d"), (today + dt.timedelta(days=DAYS_AHEAD)).strftime("%Y%m%d")
        op = make_opener()
        items = {}
        for code, name, region in COURTS:
            page = 1
            while True:
                state["progress"] = f"{name} {page}쪽 가져오는 중"
                print("  " + state["progress"], flush=True)
                d = post(op, search_body(code, page, start, end))
                rows = (d.get("data") or {}).get("dlt_srchResult") or []
                for r in rows:
                    it = convert(r, region)
                    items[it["id"]] = it
                total = to_int(((d.get("data") or {}).get("dma_pageInfo") or {}).get("totalCnt"))
                time.sleep(REQUEST_PAUSE)
                if not rows or page * PAGE_SIZE >= total or page >= 40:
                    break
                page += 1
        out = {"updatedAt": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
               "range": [start, end], "items": sorted(items.values(), key=lambda i: (i["saleDate"] or "", i["court"] or ""))}
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, DATA_FILE)
        state["progress"] = f'완료: {len(items)}건 ({out["updatedAt"]})'
        print("  " + state["progress"], flush=True)
    except Exception as e:  # 사이트 점검(01~06시) 등
        state["last_error"] = f"{type(e).__name__}: {e}"
        state["progress"] = ""
        print("  수집 실패:", state["last_error"], flush=True)
    finally:
        state["running"] = False


def data_age_hours():
    if not os.path.exists(DATA_FILE):
        return None
    return (time.time() - os.path.getmtime(DATA_FILE)) / 3600


def in_maintenance():
    return 1 <= dt.datetime.now().hour < 6   # 법원 사이트 서비스 중단 시간


def auto_refresh_loop():
    while True:
        age = data_age_hours()
        if (age is None or age >= AUTO_REFRESH_HOURS) and not in_maintenance():
            collect()
        time.sleep(600)


# ---------------------------------------------------------------- 웹 서버
class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=HERE, **kw)

    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith("/api/status"):
            age = data_age_hours()
            return self.send_json({**state, "ageHours": age})
        if self.path.startswith("/api/data"):
            if not os.path.exists(DATA_FILE):
                return self.send_json({"items": [], "updatedAt": None})
            with open(DATA_FILE, encoding="utf-8") as f:
                return self.send_json(json.load(f))
        if self.path in ("/", ""):
            self.path = "/index.html"
        if not self.path.split("?")[0] in ("/index.html",):
            self.send_error(404)
            return
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/refresh"):
            age = data_age_hours()
            if state["running"]:
                return self.send_json({"ok": False, "msg": "이미 가져오는 중입니다."})
            if in_maintenance():
                return self.send_json({"ok": False, "msg": "법원 사이트 점검 시간(01~06시)입니다."})
            if age is not None and age * 60 < MIN_MANUAL_GAP_MIN:
                left = int(MIN_MANUAL_GAP_MIN - age * 60) + 1
                return self.send_json({"ok": False, "msg": f"사이트 부담을 줄이려고 {MIN_MANUAL_GAP_MIN}분 간격으로만 갱신합니다. {left}분 뒤에 다시 눌러주세요."})
            threading.Thread(target=collect, daemon=True).start()
            return self.send_json({"ok": True, "msg": "새로 가져오기 시작했습니다."})
        self.send_error(404)


def main():
    if "--collect" in sys.argv:
        collect()
        if "--strict" in sys.argv and state["last_error"]:
            sys.exit(1)   # GitHub Actions에서 실패를 알 수 있게
        return
    url = f"http://localhost:{PORT}"
    try:
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("이미 실행 중입니다. 브라우저만 엽니다.", flush=True)
        webbrowser.open(url)
        return
    threading.Thread(target=auto_refresh_loop, daemon=True).start()
    with srv:
        print(f"경매 조회기 실행 중: {url}  (끄려면 이 창을 닫으세요)", flush=True)
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        srv.serve_forever()


if __name__ == "__main__":
    main()
