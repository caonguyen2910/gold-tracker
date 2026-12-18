from datetime import datetime
import json
import re
import sqlite3

from bs4 import BeautifulSoup
import pandas as pd
import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh

try:
  import plotly.express as px

  HAS_PLOTLY = True
except ImportError:
  HAS_PLOTLY = False

DB = "gold_prices.db"
SOURCES = {
    "Vàng Sinh Diễn": {
        "url": "https://vangsinhdien.com/",
        "fallback_url": "",
        "unit": "VND/chỉ",
        "note": (
            "Trang công khai có bảng loại vàng, tuổi vàng, mua vào, bán ra."
        ),
    },
    "SJC": {
        "url": "https://sjc.com.vn/gia-vang-online",
        "fallback_url": "https://webgia.com/gia-vang/sjc/",
        "unit": "VND/lượng",
        "note": (
            "Ưu tiên đọc từ SJC; tự động dùng nguồn dự phòng khi trang gốc tải"
            " bằng JS/chặn request."
        ),
    },
    "PNJ": {
        "url": "https://www.pnj.com.vn/site/gia-vang",
        "fallback_url": "",
        "unit": "VND/chỉ",
        "note": (
            "Hỗ trợ quét bảng HTML, khối dữ liệu động và JSON nhúng nếu có."
        ),
    },
    "DOJI": {
        "url": "https://giavang.doji.vn/",
        "fallback_url": "",
        "unit": "VND/chỉ",
        "note": (
            "Hỗ trợ quét bảng HTML, khối dữ liệu động và JSON nhúng nếu có."
        ),
    },
}

NOISE_PRODUCT_KEYWORDS = [
    "công bố thông tin",
    "báo cáo tài chính",
    "tuyển dụng",
    "liên hệ",
    "điều khoản",
    "chính sách",
    "bản đồ",
    "xăng",
    "dầu",
    "diesel",
    "ron 95",
    "ron95",
    "e5",
    "nhiên liệu",
    "lít",
]

VALID_PRODUCT_KEYWORDS = [
    "sjc",
    "pnj",
    "doji",
    "nhẫn",
    "vàng",
    "bạc",
    "thần tài",
    "9999",
    "999.9",
    "99.9",
    "24k",
    "18k",
    "15k",
    "14k",
    "10k",
    "miếng",
    "tròn",
    "vỉ",
    "thỏi",
    "lượng",
    "chỉ",
    "nữ trang",
]


def format_vnd(value) -> str:
  """Định dạng số theo chuẩn Việt Nam: 1.000.000 đ."""
  if value is None or pd.isna(value):
    return "—"
  try:
    num = int(round(float(value)))
    sign = "-" if num < 0 else ""
    abs_str = f"{abs(num):,}".replace(",", ".")
    return f"{sign}{abs_str} đ"
  except (ValueError, TypeError):
    return "—"


def init_db():
  with sqlite3.connect(DB) as con:
    con.execute("""
        CREATE TABLE IF NOT EXISTS prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            product TEXT NOT NULL,
            buy_price REAL,
            sell_price REAL,
            unit TEXT,
            captured_at TEXT NOT NULL,
            source_url TEXT
        )
        """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS source_status (
            source TEXT PRIMARY KEY,
            checked_at TEXT,
            status TEXT,
            detail TEXT
        )
        """)


def clear_all_data():
  with sqlite3.connect(DB) as con:
    con.execute("DELETE FROM prices")
    con.execute("DELETE FROM source_status")


def is_fuel_related(text: str) -> bool:
  lower = str(text or "").lower()
  return any(
      k in lower
      for k in [
          "xăng",
          "dầu",
          "diesel",
          "ron 95",
          "ron95",
          "e5",
          "nhiên liệu",
          "lít",
      ]
  )


def is_valid_product_name(name: str, source: str = "") -> bool:
  if not name:
    return False
  s = re.sub(r"\s+", " ", str(name)).strip()
  if len(s) < 2 or len(s) > 120:
    return False
  lower = s.lower()
  if any(k in lower for k in NOISE_PRODUCT_KEYWORDS):
    return False
  if re.fullmatch(r"[\d\s./:-]+", s):
    return False
  if source == "SJC":
    return any(k in lower for k in VALID_PRODUCT_KEYWORDS) or len(s) >= 3
  return any(k in lower for k in VALID_PRODUCT_KEYWORDS)


def parse_price_cell(value, default_unit="VND/chỉ"):
  """Bóc tách giá tiền hợp lý từ ô giá, hỗ trợ cả số đầy đủ lẫn số dạng 131.500 (nghìn đồng)."""
  if value is None:
    return None, default_unit
  raw = str(value).strip()
  if not raw or raw in {"-", "—", "N/A", "null"} or is_fuel_related(raw):
    return None, default_unit

  cleaned = re.sub(r"[+\-±]\s*\d+(?:[.,]\d+)?\s*%?", " ", raw)
  cleaned = re.sub(r"\b\d{1,2}\s*[kK]\b", " ", cleaned)
  cleaned = re.sub(r"\d+(?:[.,]\d+)?\s*%", " ", cleaned)

  tokens = re.findall(r"\d{1,3}(?:[.,]\d{3})+|\d{3,10}", cleaned)
  if not tokens:
    return None, default_unit

  best_num = None
  for t in tokens:
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", t):
      n = float(t.replace(".", ""))
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", t):
      n = float(t.replace(",", ""))
    else:
      n = float(t)

    if n in {999.0, 9999.0, 24.0, 18.0, 15.0, 14.0, 10.0}:
      continue

    if best_num is None or n > best_num:
      best_num = n

  if best_num is None or best_num <= 0:
    return None, default_unit

  unit = default_unit
  if 100 <= best_num < 500_000:
    return best_num * 1_000, unit

  return best_num, unit


def is_sane_gold_row(buy_price, sell_price, source: str = ""):
  if buy_price is None or sell_price is None:
    return False
  if buy_price < 50_000 or sell_price < 50_000:
    return False
  if buy_price > 5_000_000_000 or sell_price > 5_000_000_000:
    return False
  if source == "SJC":
    return 0.7 <= (sell_price / buy_price) <= 1.8
  ratio = sell_price / buy_price
  return 0.75 <= ratio <= 1.6


def fetch_html(url):
  clean_url = str(url).strip()
  headers = {
      "User-Agent": (
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
      ),
      "Accept": (
          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
      ),
      "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
  }
  r = requests.get(clean_url, headers=headers, timeout=20)
  r.raise_for_status()
  r.encoding = r.apparent_encoding or r.encoding
  return r.text


def deduplicate_rows(rows):
  seen = set()
  unique = []
  for r in rows:
    prod = re.sub(r"\s+", " ", str(r["product"])).strip()
    if is_fuel_related(prod):
      continue
    key = (prod, r["buy_price"], r["sell_price"])
    if key not in seen and prod:
      seen.add(key)
      unique.append({
          "product": prod,
          "buy_price": r["buy_price"],
          "sell_price": r["sell_price"],
          "unit": r.get("unit", "VND/chỉ"),
      })
  return unique


def parse_html_tables_smart(html, default_unit, source=""):
  soup = BeautifulSoup(html, "html.parser")
  rows = []

  for table in soup.find_all("table"):
    table_text = table.get_text(" ", strip=True).lower()
    if is_fuel_related(table_text) and not any(
        k in table_text for k in ["vàng", "sjc", "nhẫn", "bạc"]
    ):
      continue

    unit = default_unit
    if "lượng" in table_text:
      unit = "VND/lượng"
    elif "chỉ" in table_text:
      unit = "VND/chỉ"

    for tr in table.find_all("tr"):
      cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
      if len(cells) < 3:
        continue
      joined = " ".join(cells).lower()
      if is_fuel_related(joined):
        continue
      if any(
          k in joined
          for k in ["loại vàng", "mua vào", "giá mua", "khu vực", "sản phẩm"]
      ):
        if not any(
            re.search(r"\d{3,}", c.replace(".", "").replace(",", ""))
            for c in cells[1:]
        ):
          continue

      if len(cells) >= 4 and not re.search(r"\d{3,}", cells[1]):
        product_name = f"{cells[1]} ({cells[0]})"
        price_cells = cells[2:]
      else:
        product_name = cells[0]
        price_cells = cells[1:]

      if not is_valid_product_name(product_name, source=source):
        continue

      parsed_nums = []
      for cell in price_cells:
        val, u = parse_price_cell(cell, unit)
        if val is not None:
          parsed_nums.append((val, u))

      if len(parsed_nums) >= 2:
        buy_val, buy_u = parsed_nums[0]
        sell_val, sell_u = parsed_nums[1]
        if is_sane_gold_row(buy_val, sell_val, source=source):
          rows.append({
              "product": product_name,
              "buy_price": buy_val,
              "sell_price": sell_val,
              "unit": sell_u or buy_u or unit,
          })

  return rows


def parse_dynamic_blocks(html, default_unit, source=""):
  soup = BeautifulSoup(html, "html.parser")
  rows = []

  for tag in soup.find_all(["div", "li", "article", "section"]):
    text = tag.get_text(" | ", strip=True)
    if len(text) < 12 or len(text) > 240 or is_fuel_related(text):
      continue
    parts = [p.strip() for p in text.split("|") if p.strip()]
    if len(parts) < 3:
      continue

    product_name = parts[0]
    if not is_valid_product_name(product_name, source=source):
      continue

    nums = []
    for p in parts[1:]:
      val, _ = parse_price_cell(p, default_unit)
      if val is not None:
        nums.append(val)

    if len(nums) >= 2 and is_sane_gold_row(nums[0], nums[1], source=source):
      rows.append({
          "product": product_name,
          "buy_price": nums[0],
          "sell_price": nums[1],
          "unit": default_unit,
      })

  return rows


def parse_embedded_json(html, default_unit, source=""):
  rows = []
  buy_keys = {"buy", "mua", "buyprice", "muavao", "gia_mua", "giá mua"}
  sell_keys = {"sell", "ban", "sellprice", "banra", "gia_ban", "giá bán"}
  name_keys = {"name", "title", "product", "type", "loai", "ten"}

  def walk(obj):
    if isinstance(obj, dict):
      lower_map = {str(k).lower(): v for k, v in obj.items()}
      b_raw = next((lower_map[k] for k in buy_keys if k in lower_map), None)
      s_raw = next((lower_map[k] for k in sell_keys if k in lower_map), None)
      n_raw = next((lower_map[k] for k in name_keys if k in lower_map), None)

      b_val, _ = parse_price_cell(b_raw, default_unit)
      s_val, _ = parse_price_cell(s_raw, default_unit)
      if (
          n_raw
          and is_valid_product_name(str(n_raw), source=source)
          and is_sane_gold_row(b_val, s_val, source=source)
      ):
        rows.append({
            "product": str(n_raw).strip(),
            "buy_price": b_val,
            "sell_price": s_val,
            "unit": default_unit,
        })
      for v in obj.values():
        walk(v)
    elif isinstance(obj, list):
      for item in obj:
        walk(item)

  soup = BeautifulSoup(html, "html.parser")
  for script in soup.find_all("script"):
    content = script.string or script.get_text() or ""
    if not content.strip():
      continue
    for match in re.finditer(
        r"(\{[\s\S]{10,4000}?\}|\[[\s\S]{10,4000}?\])", content
    ):
      chunk = match.group(1)
      if any(k in chunk.lower() for k in ["buy", "sell", "mua", "ban", "bán"]):
        try:
          parsed = json.loads(chunk)
          walk(parsed)
        except Exception:
          continue
  return rows


def parse_source_html(source, html, default_unit):
  rows = parse_html_tables_smart(html, default_unit, source=source)
  if not rows and source != "Vàng Sinh Diễn":
    rows = parse_dynamic_blocks(html, default_unit, source=source)
  if not rows and source != "Vàng Sinh Diễn":
    rows = parse_embedded_json(html, default_unit, source=source)
  return deduplicate_rows(rows)


def save_rows(source, url, rows, detail_prefix=""):
  now = datetime.now().astimezone().isoformat(timespec="seconds")
  inserted_count = 0
  with sqlite3.connect(DB) as con:
    for row in rows:
      last = con.execute(
          """
                SELECT buy_price, sell_price FROM prices
                WHERE source = ? AND product = ?
                ORDER BY captured_at DESC, id DESC LIMIT 1
            """,
          (source, row["product"]),
      ).fetchone()

      if (
          last is None
          or last[0] != row["buy_price"]
          or last[1] != row["sell_price"]
      ):
        con.execute(
            """
                    INSERT INTO prices(source, product, buy_price, sell_price, unit, captured_at, source_url)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
            (
                source,
                row["product"],
                row["buy_price"],
                row["sell_price"],
                row.get("unit", ""),
                now,
                url,
            ),
        )
        inserted_count += 1

    detail = (
        f"{detail_prefix}Đọc được {len(rows)} dòng (lưu mới {inserted_count}"
        " thay đổi)"
        if rows
        else (
            "Không tìm thấy bảng giá hợp lệ trên HTML tĩnh; trang có thể"
            " dùng API/JS động."
        )
    )
    con.execute(
        """
            INSERT INTO source_status(source, checked_at, status, detail)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
            checked_at=excluded.checked_at, status=excluded.status, detail=excluded.detail
        """,
        (source, now, "OK" if rows else "NO_DATA", detail),
    )


def update_source(source):
  cfg = SOURCES[source]
  errors = []
  try:
    html = fetch_html(cfg["url"])
    rows = parse_source_html(source, html, cfg["unit"])
    if rows:
      save_rows(source, cfg["url"], rows)
      return len(rows), None
  except Exception as e:
    errors.append(str(e)[:200])

  fallback_url = cfg.get("fallback_url", "").strip()
  if fallback_url:
    try:
      html_fb = fetch_html(fallback_url)
      rows_fb = parse_source_html(source, html_fb, cfg["unit"])
      if rows_fb:
        save_rows(source, fallback_url, rows_fb, detail_prefix="[Dự phòng] ")
        return len(rows_fb), None
    except Exception as e:
      errors.append(str(e)[:200])

  now = datetime.now().astimezone().isoformat(timespec="seconds")
  status_code = "ERROR" if errors and not fallback_url else "NO_DATA"
  detail_msg = (
      " | ".join(errors)
      if errors
      else (
          "Không tìm thấy bảng giá hợp lệ trên HTML tĩnh; trang có thể dùng"
          " API/JS động."
      )
  )
  with sqlite3.connect(DB) as con:
    con.execute(
        """
            INSERT INTO source_status(source, checked_at, status, detail)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source) DO UPDATE SET
            checked_at=excluded.checked_at, status=excluded.status, detail=excluded.detail
        """,
        (source, now, status_code, detail_msg[:500]),
    )
  return 0, (detail_msg if status_code == "ERROR" else None)


def load_prices():
  with sqlite3.connect(DB) as con:
    df = pd.read_sql_query(
        """
            SELECT source, product, buy_price, sell_price, unit, captured_at, source_url
            FROM prices ORDER BY captured_at DESC, id DESC
        """,
        con,
    )
    if not df.empty:
      df = df[~df["product"].apply(is_fuel_related)].copy()
    return df


def load_status():
  with sqlite3.connect(DB) as con:
    return pd.read_sql_query(
        "SELECT * FROM source_status ORDER BY source", con
    )


def format_time_series(series):
  return pd.to_datetime(series, errors="coerce").dt.strftime(
      "%H:%M:%S %d/%m/%Y"
  )


def classify_group(product_name: str) -> str:
  p = str(product_name or "").lower()
  if "bạc" in p:
    return "Bạc"
  if any(k in p for k in ["nhẫn", "thần tài", "999.9", "99.9", "9999"]):
    return "Nhẫn tròn / 999.9 / Thần tài"
  if any(k in p for k in ["10k", "14k", "15k", "18k", "24k"]):
    return "Vàng trang sức (K)"
  if any(k in p for k in ["sjc", "miếng", "1l", "10l", "1kg", "chỉ"]):
    return "Vàng miếng / SJC"
  return "Khác"


st.set_page_config(page_title="Gold Tracker", page_icon="🪙", layout="wide")
init_db()

st.title("🪙 Gold Tracker – Theo dõi giá vàng & bạc")
st.caption(
    "Tự kiểm tra nguồn mỗi 5 phút khi ứng dụng đang mở • Giá mang tính tham"
    " khảo, cần đối chiếu website gốc."
)

st_autorefresh(interval=300_000, key="five_min_refresh")

with st.sidebar:
  st.header("Nguồn dữ liệu")
  selected = st.multiselect(
      "Chọn website cần theo dõi", list(SOURCES), default=list(SOURCES)
  )
  st.caption("Chu kỳ kiểm tra: 5 phút")
  if st.button("🔄 Cập nhật ngay", use_container_width=True, type="primary"):
    if not selected:
      st.warning("Vui lòng chọn ít nhất 1 nguồn dữ liệu.")
    else:
      with st.spinner("Đang đọc các website..."):
        results = [(s, *update_source(s)) for s in selected]
      for s, count, err in results:
        if err:
          st.error(f"**{s}**: {err}")
        elif count == 0:
          st.warning(f"**{s}**: Không tìm thấy bảng giá hợp lệ")
        else:
          st.success(f"**{s}**: đọc được {count} dòng")

  st.divider()
  if st.button(
      "🧹 Xóa dữ liệu cũ & Cập nhật lại",
      use_container_width=True,
      help="Dọn toàn bộ bản ghi cũ trong DB và lấy lại dữ liệu sạch",
  ):
    clear_all_data()
    st.session_state.pop("last_auto_fetch", None)
    if selected:
      with st.spinner("Đang làm sạch và cập nhật lại..."):
        for s in selected:
          update_source(s)
      st.session_state["last_auto_fetch"] = datetime.now().timestamp()
    st.rerun()

data = load_prices()
last_run = st.session_state.get("last_auto_fetch")
now_ts = datetime.now().timestamp()
if selected and (data.empty or last_run is None or now_ts - last_run >= 300):
  for s in selected:
    update_source(s)
  st.session_state["last_auto_fetch"] = now_ts
  data = load_prices()

status = load_status()

if not data.empty and selected:
  data_filtered = data[data["source"].isin(selected)].copy()
else:
  data_filtered = pd.DataFrame(columns=data.columns)

c1, c2, c3 = st.columns(3)
ok_sources = (
    len(status[(status["status"] == "OK") & (status["source"].isin(selected))])
    if not status.empty
    else 0
)
c1.metric("Nguồn hoạt động", f"{ok_sources} / {len(selected)}")
c2.metric("Bản ghi đã lưu", f"{len(data):,}".replace(",", "."))

if not data_filtered.empty:
  latest_all = data_filtered.drop_duplicates(
      subset=["source", "product"], keep="first"
  ).copy()
  last_time = format_time_series(latest_all["captured_at"]).iloc[0]
  c3.metric("Cập nhật gần nhất", last_time.split(" ")[0])
else:
  c3.metric("Cập nhật gần nhất", "—")

st.divider()

if not data_filtered.empty:
  active_sources = data_filtered["source"].unique().tolist()
  missing_sources = [s for s in selected if s not in active_sources]
  if missing_sources:
    st.warning(
        f"⚠️ Chưa có dữ liệu từ: **{', '.join(missing_sources)}** (các trang"
        " này có thể nạp dữ liệu qua API riêng hoặc chặn request tĩnh)."
    )

  col_head, col_filter = st.columns([2, 1.5])
  with col_head:
    st.subheader("So sánh giá giữa các nguồn")
  with col_filter:
    asset_type = st.radio(
        "Lọc nhóm sản phẩm", ["Tất cả", "Vàng", "Bạc"], horizontal=True
    )

  latest = data_filtered.drop_duplicates(
      subset=["source", "product"], keep="first"
  ).copy()
  latest["spread"] = latest["sell_price"] - latest["buy_price"]
  latest["captured_fmt"] = format_time_series(latest["captured_at"])
  latest["nhom"] = latest["product"].apply(classify_group)

  if asset_type == "Bạc":
    latest = latest[latest["nhom"] == "Bạc"]
  elif asset_type == "Vàng":
    latest = latest[latest["nhom"] != "Bạc"]

  if not latest.empty:
    min_sell_row = latest.loc[latest["sell_price"].idxmin()]
    max_buy_row = latest.loc[latest["buy_price"].idxmax()]
    s1, s2 = st.columns(2)
    s1.info(
        f"🏷️ **Bán ra thấp nhất:** **{min_sell_row['source']}** —"
        f" {min_sell_row['product']}"
        f" (**{format_vnd(min_sell_row['sell_price'])}**)"
    )
    s2.success(
        f"💰 **Mua vào cao nhất:** **{max_buy_row['source']}** —"
        f" {max_buy_row['product']}"
        f" (**{format_vnd(max_buy_row['buy_price'])}**)"
    )

  tab_compare, tab_detail = st.tabs(
      ["📊 Bảng so sánh đối chiếu", "📋 Danh sách chi tiết đầy đủ"]
  )

  with tab_compare:
    if latest.empty:
      st.info("Không có dữ liệu phù hợp với bộ lọc hiện tại.")
    else:
      source_summary = (
          latest.groupby("source", as_index=False)
          .agg(
              so_loai=("product", "count"),
              mua_thap_nhat=("buy_price", "min"),
              mua_cao_nhat=("buy_price", "max"),
              ban_thap_nhat=("sell_price", "min"),
              ban_cao_nhat=("sell_price", "max"),
          )
          .sort_values("ban_thap_nhat")
      )

      st.markdown("**1. Đối chiếu nhanh giữa các bên (theo nhóm đang lọc)**")
      st.dataframe(
          pd.DataFrame({
              "Nguồn": source_summary["source"],
              "Số dòng": source_summary["so_loai"],
              "Mua vào thấp nhất": source_summary["mua_thap_nhat"].apply(
                  format_vnd
              ),
              "Mua vào cao nhất": source_summary["mua_cao_nhat"].apply(
                  format_vnd
              ),
              "Bán ra thấp nhất": source_summary["ban_thap_nhat"].apply(
                  format_vnd
              ),
              "Bán ra cao nhất": source_summary["ban_cao_nhat"].apply(
                  format_vnd
              ),
          }),
          use_container_width=True,
          hide_index=True,
      )

      st.markdown(
          "**2. Xếp hạng từng sản phẩm theo Giá bán ra (từ thấp đến cao)**"
      )
      group_options = ["Tất cả nhóm"] + sorted(
          latest["nhom"].unique().tolist()
      )
      selected_group = st.selectbox(
          "Lọc theo nhóm loại", group_options, key="compare_group_filter"
      )

      ranked = latest.copy()
      if selected_group != "Tất cả nhóm":
        ranked = ranked[ranked["nhom"] == selected_group]
      ranked = ranked.sort_values(
          ["sell_price", "source"], ascending=[True, True]
      )

      st.dataframe(
          pd.DataFrame({
              "Nhóm": ranked["nhom"],
              "Nguồn": ranked["source"],
              "Loại vàng / bạc": ranked["product"],
              "Bán ra": ranked["sell_price"].apply(format_vnd),
              "Mua vào": ranked["buy_price"].apply(format_vnd),
              "Chênh lệch": ranked["spread"].apply(format_vnd),
              "Đơn vị": ranked["unit"],
              "Thời điểm": ranked["captured_fmt"],
          }),
          use_container_width=True,
          hide_index=True,
      )

  with tab_detail:
    latest_display = pd.DataFrame({
        "Nguồn": latest["source"],
        "Nhóm": latest["nhom"],
        "Loại vàng / bạc": latest["product"],
        "Mua vào": latest["buy_price"].apply(format_vnd),
        "Bán ra": latest["sell_price"].apply(format_vnd),
        "Chênh lệch": latest["spread"].apply(format_vnd),
        "Đơn vị": latest["unit"],
        "Thời điểm ghi nhận": latest["captured_fmt"],
    })

    st.dataframe(
        latest_display,
        use_container_width=True,
        hide_index=True,
    )

  st.subheader("Biểu đồ lịch sử giá")
  products = latest["product"].dropna().unique().tolist()
  if products:
    col_p, col_s = st.columns([2, 2])
    with col_p:
      chosen_product = st.selectbox(
          "Chọn loại vàng / bạc để xem lịch sử", products
      )

    hist = data_filtered[data_filtered["product"] == chosen_product].copy()
    hist["captured_at"] = pd.to_datetime(hist["captured_at"], errors="coerce")
    hist = hist.dropna(subset=["captured_at"]).sort_values("captured_at")

    available_hist_sources = hist["source"].dropna().unique().tolist()
    with col_s:
      chosen_sources = st.multiselect(
          "Lọc nguồn trên biểu đồ",
          options=available_hist_sources,
          default=available_hist_sources,
          key="chart_sources",
      )

    if chosen_sources:
      hist = hist[hist["source"].isin(chosen_sources)]

    if hist.empty:
      st.info("Không có dữ liệu lịch sử cho bộ lọc hiện tại.")
    else:
      if len(hist) == 1:
        row0 = hist.iloc[0]
        st.caption(
            "Hiện mới có 1 mốc thời gian ghi nhận"
            f" ({row0['captured_at'].strftime('%H:%M:%S %d/%m/%Y')}) tại"
            f" nguồn **{row0['source']}** — Mua vào:"
            f" **{format_vnd(row0['buy_price'])}** | Bán ra:"
            f" **{format_vnd(row0['sell_price'])}**. Biểu đồ sẽ vẽ đường nối"
            " khi có thêm mốc dữ liệu mới."
        )

      hist_melted = hist.melt(
          id_vars=["captured_at", "source"],
          value_vars=["buy_price", "sell_price"],
          var_name="price_type",
          value_name="price",
      ).dropna(subset=["price"])

      hist_melted["series_label"] = hist_melted.apply(
          lambda r: (
              f"{r['source']} - {'Mua vào' if r['price_type'] == 'buy_price' else 'Bán ra'}"
          ),
          axis=1,
      )
      hist_melted["price_vnd_str"] = hist_melted["price"].apply(format_vnd)

      if HAS_PLOTLY:
        fig = px.line(
            hist_melted,
            x="captured_at",
            y="price",
            color="series_label",
            markers=True,
            custom_data=["price_vnd_str"],
            labels={
                "captured_at": "Thời gian ghi nhận",
                "price": "Giá (VNĐ)",
                "series_label": "Nguồn & Loại giá",
            },
        )
        fig.update_traces(
            marker=dict(size=9),
            hovertemplate=(
                "<b>%{fullData.name}</b><br>Thời gian: %{x}<br>Giá:"
                " %{customdata[0]}<extra></extra>"
            ),
        )
        fig.update_layout(
            yaxis=dict(tickformat=",.0f", automargin=True),
            xaxis=dict(
                tickformat="%H:%M:%S\n%d/%m",
                automargin=True,
            ),
            legend=dict(
                orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1
            ),
            hovermode="x unified",
            height=430,
        )
        st.plotly_chart(fig, use_container_width=True)
      else:
        st.caption(
            "Mẹo: Cài thêm `plotly` (`python -m pip install plotly`) để biểu"
            " đồ hiển thị đầy đủ trục giá và chú thích mượt hơn."
        )
        pivot_sell = hist.pivot_table(
            index="captured_at",
            columns="source",
            values="sell_price",
            aggfunc="last",
        )
        st.line_chart(pivot_sell)

  st.download_button(
      "📥 Tải toàn bộ lịch sử CSV",
      data.to_csv(index=False).encode("utf-8-sig"),
      file_name="lich_su_gia_vang.csv",
      mime="text/csv",
  )
else:
  st.info(
      "Chưa có dữ liệu cho các nguồn đã chọn. Nhấn **“Cập nhật ngay”** ở thanh"
      " bên trái."
  )

st.divider()
st.subheader("Trạng thái các nguồn dữ liệu")
if not status.empty:
  status_display = status.copy()
  status_display["checked_at"] = format_time_series(
      status_display["checked_at"]
  )
  st.dataframe(
      status_display.rename(
          columns={
              "source": "Nguồn",
              "checked_at": "Lần kiểm tra",
              "status": "Trạng thái",
              "detail": "Chi tiết",
          }
      ),
      use_container_width=True,
      hide_index=True,
  )

with st.expander("Xem danh sách website đang cấu hình"):
  for name, cfg in SOURCES.items():
    st.markdown(f"- **{name}** — [{cfg['url']}]({cfg['url']})  \n  {cfg['note']}")