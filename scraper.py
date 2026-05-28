"""
求人サイト企業リスト作成ツール
対応サイト: マイナビ転職 / リクルートダイレクトスカウト / Indeed Japan / Green
出力: CSV (企業名, URL, 掲載サイト, 取得日時)

必要ライブラリ:
    pip install requests beautifulsoup4 lxml playwright
    playwright install chromium
"""

import re
import csv
import time
import random
import logging
import argparse
from datetime import datetime
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urljoin, urlencode, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

# ────────────────────────────────────────────────────────
# ロギング設定
# ────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


# ────────────────────────────────────────────────────────
# データ構造
# ────────────────────────────────────────────────────────
@dataclass
class Company:
    name: str
    url: str
    source_site: str
    fetched_at: str = ""
    # 企業詳細情報（enrich_companies() で補完）
    official_hp: str = ""
    capital: str = ""
    phone: str = ""
    address: str = ""
    business: str = ""

    def __post_init__(self):
        if not self.fetched_at:
            self.fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ────────────────────────────────────────────────────────
# robots.txt チェッカー
# ────────────────────────────────────────────────────────
class RobotsChecker:
    _cache: dict = {}

    @classmethod
    def can_fetch(cls, url: str, ua: str = "Python/scraper") -> bool:
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if base not in cls._cache:
            rp = RobotFileParser()
            rp.set_url(f"{base}/robots.txt")
            try:
                rp.read()
                cls._cache[base] = rp
            except Exception:
                return True  # 取得不可の場合は許可とみなす
        return cls._cache[base].can_fetch(ua, url)


# ────────────────────────────────────────────────────────
# ベーススクレイパー (requests + BeautifulSoup)
# ────────────────────────────────────────────────────────
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
]


class BaseScraper:
    SITE_NAME = "Base"

    def __init__(self, keyword: str, max_pages: int = 3, delay: float = 2.5, debug: bool = False):
        self.keyword = keyword
        self.max_pages = max_pages
        self.delay = delay
        self.debug = debug
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
            "Connection": "keep-alive",
        })

    def _get(self, url: str) -> Optional[BeautifulSoup]:
        if not RobotsChecker.can_fetch(url):
            logger.warning(f"robots.txt により取得不可: {url}")
            return None
        try:
            resp = self.session.get(url, timeout=15)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding
            return BeautifulSoup(resp.text, "lxml")
        except requests.RequestException as e:
            logger.error(f"取得失敗 {url}: {e}")
            return None

    def _sleep(self):
        time.sleep(self.delay + random.uniform(0.5, 1.5))

    def scrape(self) -> list:
        raise NotImplementedError


# ────────────────────────────────────────────────────────
# Playwright ベーススクレイパー (JS レンダリング対応)
# ────────────────────────────────────────────────────────
class PlaywrightBaseScraper(BaseScraper):
    """JavaScript が必要なサイト用の Playwright ベーススクレイパー"""

    def _get_with_playwright(
        self,
        url: str,
        wait_selector: Optional[str] = None,
        debug_save_path: Optional[str] = None,
    ) -> Optional[BeautifulSoup]:
        # まず Playwright を試みる
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
                context = browser.new_context(
                    user_agent=random.choice(USER_AGENTS),
                    locale="ja-JP",
                    viewport={"width": 1280, "height": 800},
                )
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)

                if wait_selector:
                    try:
                        page.wait_for_selector(wait_selector, timeout=8000)
                    except Exception:
                        pass

                time.sleep(2)
                html = page.content()

                if debug_save_path:
                    with open(debug_save_path, "w", encoding="utf-8") as dbf:
                        dbf.write(html)
                    logger.info(f"  [DEBUG] HTML を保存しました → {debug_save_path}")
                    logger.info(f"  [DEBUG] ブラウザで開いて企業名のタグを右クリック→検証で確認してください")

                browser.close()
                return BeautifulSoup(html, "lxml")

        except Exception as e:
            # Playwright が使えない環境 (Renderなど) では requests にフォールバック
            logger.warning(f"Playwright 失敗、requests にフォールバックします: {e}")
            return self._get_with_requests_fallback(url, debug_save_path)

    def _get_with_requests_fallback(
        self,
        url: str,
        debug_save_path: Optional[str] = None,
    ) -> Optional[BeautifulSoup]:
        """Playwright が使えない環境向け requests フォールバック"""
        headers = {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ja-JP,ja;q=0.9,en-US;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
            "Referer": "https://www.google.com/",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "cross-site",
        }
        try:
            resp = self.session.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
            resp.encoding = resp.apparent_encoding
            html = resp.text

            if debug_save_path:
                with open(debug_save_path, "w", encoding="utf-8") as dbf:
                    dbf.write(html)
                logger.info(f"  [DEBUG] HTML を保存しました → {debug_save_path}")

            return BeautifulSoup(html, "lxml")
        except Exception as e:
            logger.error(f"requests フォールバック失敗 {url}: {e}")
            return None


# ════════════════════════════════════════════════════════
# 各サイト スクレイパー実装
# ════════════════════════════════════════════════════════

# ────────────────────────────────────────────────────────
# 1. マイナビ転職
#    URL: https://tenshoku.mynavi.jp/list/
#    企業名: .cassetteRecruit__name  (求人カード内)
# ────────────────────────────────────────────────────────
class MynaviScraper(BaseScraper):
    SITE_NAME = "マイナビ転職"
    BASE_URL = "https://tenshoku.mynavi.jp/list/"

    def scrape(self) -> list:
        companies: list[Company] = []
        seen: set[str] = set()

        for page in range(1, self.max_pages + 1):
            # マイナビはページネーションが pg{n} の形式
            pg_suffix = f"pg{page}/" if page > 1 else ""
            url = f"{self.BASE_URL}{pg_suffix}?keyword={self.keyword}"
            logger.info(f"[{self.SITE_NAME}] ページ {page} 取得中: {url}")

            soup = self._get(url)
            if not soup:
                break

            # 企業名セレクタ候補を複数試す
            selectors = [
                ".cassetteRecruit__name",
                ".cassetteRecruit .name",
                "[class*='companyName']",
                ".jobOfferCompany",
                "p.cassette__company",
            ]
            found = False
            for sel in selectors:
                cards = soup.select(sel)
                if cards:
                    found = True
                    for card in cards:
                        name = card.get_text(strip=True)
                        # " | キャッチコピー" など区切り文字以降を除去
                        for sep in [" | ", "｜", " ｜", "｜ "]:
                            if sep in name:
                                name = name.split(sep)[0].strip()
                                break
                        link = card.find_parent("a")
                        href = link["href"] if link else ""
                        full_url = urljoin("https://tenshoku.mynavi.jp", href) if href else url
                        if name and name not in seen:
                            seen.add(name)
                            companies.append(Company(name=name, url=full_url, source_site=self.SITE_NAME))
                    logger.info(f"  → {len(cards)} 件取得 (selector: {sel})")
                    break

            if not found:
                logger.warning(f"  [{self.SITE_NAME}] セレクタでデータを取得できませんでした (HTML構造が変わった可能性)")

            self._sleep()

        logger.info(f"[{self.SITE_NAME}] 合計 {len(companies)} 社")
        return companies


# ────────────────────────────────────────────────────────
# 2. リクルートダイレクトスカウト
#    URL: https://directscout.recruit.co.jp/corp/search/
#    企業名: .corp-name, [class*='CorpName'] など
#    ※ SPA のため Playwright 使用
# ────────────────────────────────────────────────────────
class RecruitDirectScoutScraper(PlaywrightBaseScraper):
    SITE_NAME = "リクルートダイレクトスカウト"
    BASE_URL = "https://directscout.recruit.co.jp/job_search"

    def scrape(self) -> list:
        companies: list[Company] = []
        seen: set[str] = set()

        for page in range(1, self.max_pages + 1):
            params = {"fw": self.keyword, "page": page}
            url = f"{self.BASE_URL}?{urlencode(params)}"
            logger.info(f"[{self.SITE_NAME}] ページ {page} 取得中: {url}")

            soup = self._get_with_playwright(
                url,
                wait_selector="[class*='corp'], [class*='Corp'], [class*='company']",
                debug_save_path=f"debug_recruit_p{page}.html" if self.debug else None,
            )
            if not soup:
                break

            selectors = [
                "[class*='CorpName']",
                "[class*='corp-name']",
                ".corp_name",
                "h2[class*='name']",
                "[class*='CompanyName']",
            ]
            found = False
            for sel in selectors:
                cards = soup.select(sel)
                if cards:
                    found = True
                    for card in cards:
                        name = card.get_text(strip=True)
                        link = card.find_parent("a") or card.find("a")
                        href = link["href"] if link else ""
                        full_url = urljoin("https://directscout.recruit.co.jp", href) if href else url
                        if name and name not in seen and len(name) < 100:
                            seen.add(name)
                            companies.append(Company(name=name, url=full_url, source_site=self.SITE_NAME))
                    logger.info(f"  → {len(cards)} 件取得 (selector: {sel})")
                    break

            if not found:
                logger.warning(
                    f"  [{self.SITE_NAME}] 0件: セレクタが一致しませんでした。\n"
                    f"  → --debug オプションで debug_recruit_p{page}.html を確認してください。"
                )

            self._sleep()

        logger.info(f"[{self.SITE_NAME}] 合計 {len(companies)} 社")
        return companies


# ────────────────────────────────────────────────────────
# 3. Indeed Japan
#    RSS フィード経由で企業名を取得 (JS不要・Render対応)
#    RSS URL: https://jp.indeed.com/rss?q=...&l=...
# ────────────────────────────────────────────────────────
class IndeedScraper(BaseScraper):
    SITE_NAME = "Indeed Japan"
    RSS_URL = "https://jp.indeed.com/rss"

    def scrape(self) -> list:
        companies: list[Company] = []
        seen: set[str] = set()

        for page in range(self.max_pages):
            params = {"q": self.keyword, "l": "日本", "start": page * 10, "limit": 25}
            url = f"{self.RSS_URL}?{urlencode(params)}"
            logger.info(f"[{self.SITE_NAME}] ページ {page + 1} 取得中 (RSS): {url}")

            try:
                resp = self.session.get(url, timeout=15)
                resp.raise_for_status()
                # RSS は XML なので lxml-xml パーサーで解析
                soup = BeautifulSoup(resp.content, "lxml-xml")
            except Exception as e:
                logger.error(f"RSS 取得失敗: {e}")
                break

            items = soup.select("item")
            if not items:
                logger.warning(f"  [{self.SITE_NAME}] RSS アイテムが0件でした")
                break

            for item in items:
                # <source> タグに企業名が入っている
                source_el = item.select_one("source")
                name = source_el.get_text(strip=True) if source_el else ""

                # <source url="..."> に企業ページURLが入っている
                company_url = source_el.get("url", "") if source_el else ""
                if not company_url:
                    link_el = item.select_one("link")
                    company_url = link_el.get_text(strip=True) if link_el else ""

                if name and name not in seen:
                    seen.add(name)
                    companies.append(Company(name=name, url=company_url, source_site=self.SITE_NAME))

            logger.info(f"  → {len(items)} 件処理 (累計 {len(companies)} 社)")
            self._sleep()

        logger.info(f"[{self.SITE_NAME}] 合計 {len(companies)} 社")
        return companies


# ────────────────────────────────────────────────────────
# 4. Green (ITエンジニア・クリエイター特化)
#    URL: https://www.green-japan.com/search
#    構造: React (CSS-in-JS) のため固定クラス名を使用
#      - 求人タイトル: h2.job-offer-name
#      - 企業ページURL: a[href*="/companies/"] または a[href*="/company/"]
#      - 企業名: 企業ページリンクの直下テキスト or alt属性から取得
#    ※ JS レンダリングのため Playwright 使用
# ────────────────────────────────────────────────────────
class GreenScraper(PlaywrightBaseScraper):
    SITE_NAME = "Green"
    BASE_URL = "https://www.green-japan.com"

    def scrape(self) -> list:
        companies: list[Company] = []
        seen: set[str] = set()

        from urllib.parse import quote
        kw_encoded = quote(self.keyword)

        for page in range(1, self.max_pages + 1):
            # Green の検索URLは /search?query=... 形式
            url = f"{self.BASE_URL}/search?query={kw_encoded}&page={page}"
            logger.info(f"[{self.SITE_NAME}] ページ {page} 取得中: {url}")

            soup = self._get_with_playwright(
                url,
                wait_selector="h2.job-offer-name, a[href*='/companies/']",
                debug_save_path=f"debug_green_p{page}.html" if self.debug else None,
            )
            if not soup:
                break

            found = False

            # 求人カードは a[href="/company/{id}/job/{id}"] で囲まれている
            # テキスト構造: "企業名 + N人 + N年設立 + 求人タイトル..."
            # → 正規表現で先頭の企業名部分だけを抽出する
            company_links = soup.select("a[href*='/company/']")
            if company_links:
                found = True
                for link in company_links:
                    href = link.get("href", "")
                    # hrefから企業IDを取り出して企業ページURLを組み立てる
                    # 例: /company/11130/job/316093 → /company/11130
                    m = re.match(r'(/company/\d+)', href)
                    if not m:
                        continue
                    company_path = m.group(1)
                    full_url = self.BASE_URL + company_path

                    # テキスト先頭から「N人」または「N年設立」の直前までが企業名
                    full_text = link.get_text(strip=True)
                    name_m = re.match(r'^(.+?)(?=\d+人|\d+年設立)', full_text)
                    name = name_m.group(1).strip() if name_m else full_text[:60].strip()
                    # "New" などのバッジ文字を除去
                    name = re.sub(r'^(New|NEW|HOT|注目)\s*', '', name).strip()

                    if name and name not in seen and len(name) < 80:
                        seen.add(name)
                        companies.append(Company(name=name, url=full_url, source_site=self.SITE_NAME))
                logger.info(f"  → {len(company_links)} 件取得 (selector: a[href*='/company/'])")

            if not found:
                logger.warning(
                    f"  [{self.SITE_NAME}] 0件: セレクタが一致しませんでした。\n"
                    f"  → --debug オプションで debug_green_p{page}.html を保存して確認してください。\n"
                    f"     ブラウザで開き、企業名リンクを右クリック→検証→hrefの値を確認してください。"
                )

            self._sleep()

        logger.info(f"[{self.SITE_NAME}] 合計 {len(companies)} 社")
        return companies



# ────────────────────────────────────────────────────────
# 企業詳細情報 エンリッチャー
# Google検索で公式HPを特定 → 会社概要ページから5項目を抽出
# ────────────────────────────────────────────────────────

# 会社概要ページによく使われるパスキーワード
_ABOUT_PATHS = [
    "company", "corp", "about", "gaisha", "kaisha",
    "会社概要", "企業情報", "corporate", "profile",
]

# 抽出対象のラベルと正規表現パターン

_FIELD_PATTERNS = {
    "capital":  [re.compile("資本金[\\s\\S:：]{0,5}?([^\\n<]{1,40})")],
    "phone":    [re.compile("(?:電話|TEL|Tel)[\\s\\S:：]{0,5}?([0-9０-９\\-－\\(（\\)）\\s]{7,20})"),
                 re.compile("(\\d{2,4}[-－]\\d{2,4}[-－]\\d{3,4})")],
    "address":  [re.compile("(?:所在地|住所|本社)[\\s\\S:：]{0,5}?([^\\n<]{5,80})"),
                 re.compile("〒\\d{3}-\\d{4}\\s*([^\\n<]{5,60})")],
    "business": [re.compile("(?:事業内容|主な事業|業務内容|サービス内容)[\\s\\S:：]{0,5}?([^\\n<]{10,150})")],
}


def _google_search_official_hp(company_name: str, session: requests.Session) -> str:
    """DuckDuckGo HTML検索で企業の公式HPを取得する (Render対応)"""
    # 除外ドメイン（求人サイト・SNSなど）
    exclude = [
        "mynavi", "indeed", "green-japan", "recruit", "linkedin",
        "wantedly", "doda", "rikunabi", "google", "youtube",
        "twitter", "x.com", "facebook", "instagram", "wikipedia",
        "amazon", "rakuten", "yahoo", "duckduckgo",
    ]

    query = f"{company_name} 公式サイト 会社概要"

    # ① DuckDuckGo HTML検索
    try:
        resp = session.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            timeout=12,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
                "Accept-Language": "ja-JP,ja;q=0.9",
                "Referer": "https://duckduckgo.com/",
            }
        )
        soup = BeautifulSoup(resp.text, "lxml")
        for a in soup.select("a.result__url, a.result__a"):
            href = a.get("href", "")
            # DuckDuckGo のリダイレクトURLを展開
            if "uddg=" in href:
                from urllib.parse import unquote
                href = unquote(href.split("uddg=")[-1].split("&")[0])
            if not href.startswith("http"):
                href = "https://" + href.strip()
            parsed = urlparse(href)
            domain = parsed.netloc.lower()
            if any(ex in domain for ex in exclude):
                continue
            if parsed.scheme in ("http", "https") and "." in domain:
                return href
    except Exception as e:
        logger.debug(f"DuckDuckGo検索失敗 ({company_name}): {e}")

    # ② Bing検索にフォールバック
    try:
        resp = session.get(
            "https://www.bing.com/search",
            params={"q": query},
            timeout=12,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
                "Accept-Language": "ja-JP,ja;q=0.9",
            }
        )
        soup = BeautifulSoup(resp.text, "lxml")
        for a in soup.select("li.b_algo h2 a, #b_results h2 a"):
            href = a.get("href", "")
            if not href.startswith("http"):
                continue
            parsed = urlparse(href)
            domain = parsed.netloc.lower()
            if any(ex in domain for ex in exclude):
                continue
            if "." in domain:
                return href
    except Exception as e:
        logger.debug(f"Bing検索失敗 ({company_name}): {e}")

    return ""


def _find_about_page(base_url: str, session: requests.Session) -> str:
    """公式HPから会社概要ページのURLを探す"""
    try:
        resp = session.get(base_url, timeout=10)
        soup = BeautifulSoup(resp.text, "lxml")
        for a in soup.select("a[href]"):
            href = a.get("href", "").lower()
            text = a.get_text(strip=True)
            if any(kw in href or kw in text for kw in _ABOUT_PATHS):
                return urljoin(base_url, a.get("href", ""))
    except Exception:
        pass
    return base_url


def _extract_company_info(url: str, session: requests.Session) -> dict:
    """URLのページから企業情報を抽出する"""
    result = {"capital": "", "phone": "", "address": "", "business": ""}
    try:
        resp = session.get(url, timeout=10)
        resp.encoding = resp.apparent_encoding
        text = resp.text

        for field, patterns in _FIELD_PATTERNS.items():
            for pat in patterns:
                m = pat.search(text)
                if m:
                    value = m.group(1).strip()
                    # HTMLタグを除去
                    value = re.sub(r'<[^>]+>', '', value).strip()
                    # 空白の正規化
                    value = re.sub(r'\s+', ' ', value)
                    if value:
                        result[field] = value[:100]
                        break
    except Exception as e:
        logger.debug(f"ページ解析失敗 ({url}): {e}")
    return result


def enrich_companies(companies: list, delay: float = 1.5) -> list:
    """
    企業リストに公式HP・資本金・電話・住所・事業内容を補完する

    Parameters
    ----------
    companies : scrape() で取得した Company リスト
    delay     : 企業ごとのリクエスト間隔（秒）
    """
    session = requests.Session()
    session.headers.update({
        "User-Agent": random.choice(USER_AGENTS),
        "Accept-Language": "ja-JP,ja;q=0.9",
    })

    total = len(companies)
    for i, company in enumerate(companies, 1):
        logger.info(f"  [{i}/{total}] {company.name} の情報を取得中...")

        # ① 公式HP を Google検索で特定
        hp = _google_search_official_hp(company.name, session)
        if not hp:
            logger.warning(f"    公式HP が見つかりませんでした")
            time.sleep(delay)
            continue

        company.official_hp = hp
        logger.info(f"    公式HP: {hp}")

        # ② 会社概要ページを探す
        about_url = _find_about_page(hp, session)

        # ③ 会社概要ページから5項目を抽出
        info = _extract_company_info(about_url, session)
        company.capital  = info["capital"]
        company.phone    = info["phone"]
        company.address  = info["address"]
        company.business = info["business"]

        found = [k for k, v in info.items() if v]
        logger.info(f"    取得項目: {found if found else '(なし)'}")

        time.sleep(delay + random.uniform(0.3, 0.8))

    return companies

# ────────────────────────────────────────────────────────
# CSV 出力
# ────────────────────────────────────────────────────────
def save_to_csv(companies: list, output_path: str) -> None:
    if not companies:
        logger.warning("取得データが 0 件のため CSV を出力しません")
        return

    fieldnames = ["企業名", "掲載サイトURL", "掲載サイト", "取得日時",
                  "公式HP", "資本金", "代表電話番号", "所在地", "事業内容"]
    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for c in companies:
            writer.writerow({
                "企業名": c.name,
                "掲載サイトURL": c.url,
                "掲載サイト": c.source_site,
                "取得日時": c.fetched_at,
                "公式HP": c.official_hp,
                "資本金": c.capital,
                "代表電話番号": c.phone,
                "所在地": c.address,
                "事業内容": c.business,
            })

    logger.info(f"✅ CSV 保存完了: {output_path}  ({len(companies)} 件)")


# ────────────────────────────────────────────────────────
# サイト登録
# ────────────────────────────────────────────────────────
SCRAPERS: dict = {
    "mynavi":   MynaviScraper,
    "recruit":  RecruitDirectScoutScraper,
    "indeed":   IndeedScraper,
    "green":    GreenScraper,
}

SITE_LABELS = {
    "mynavi":   "マイナビ転職",
    "recruit":  "リクルートダイレクトスカウト",
    "indeed":   "Indeed Japan",
    "green":    "Green",
}


# ────────────────────────────────────────────────────────
# メイン関数 (ライブラリとして使う場合のエントリポイント)
# ────────────────────────────────────────────────────────
def run(
    keyword: str,
    sites: list = None,
    max_pages: int = 3,
    delay: float = 2.5,
    output_path: Optional[str] = None,
    debug: bool = False,
    enrich: bool = False,
    enrich_delay: float = 1.5,
) -> list:
    """
    Parameters
    ----------
    keyword      : 検索キーワード（例: "エンジニア", "営業"）
    sites        : 対象サイトキーのリスト。None の場合は全サイト
                   例: ["mynavi", "indeed", "green", "recruit"]
    max_pages    : 1 サイトあたりの最大ページ数
    delay        : リクエスト間隔（秒）
    output_path  : CSV 保存先。None の場合は自動生成
    debug        : True にすると取得した HTML を debug_*.html に保存
    enrich       : True にすると企業詳細情報（HP・資本金・電話・住所・事業内容）を取得
    enrich_delay : 企業情報取得時のリクエスト間隔（秒）
    """
    if sites is None:
        sites = list(SCRAPERS.keys())

    if debug:
        logger.info("[DEBUG モード] 取得 HTML を debug_*.html に保存します")

    all_companies: list[Company] = []

    for site_key in sites:
        cls = SCRAPERS.get(site_key.lower())
        if not cls:
            logger.warning(f"不明なサイトキー: '{site_key}'  スキップします")
            logger.info(f"  利用可能なキー: {list(SCRAPERS.keys())}")
            continue

        logger.info(f"\n{'='*50}")
        logger.info(f"  {SITE_LABELS.get(site_key, site_key)} を処理中...")
        logger.info(f"{'='*50}")
        scraper = cls(keyword=keyword, max_pages=max_pages, delay=delay, debug=debug)
        all_companies.extend(scraper.scrape())

    # 重複排除（企業名 + サイト の組み合わせで判定）
    seen: set = set()
    unique: list[Company] = []
    for c in all_companies:
        key = (c.name.strip(), c.source_site)
        if key not in seen:
            seen.add(key)
            unique.append(c)

    logger.info(f"\n{'='*50}")
    logger.info(f"  取得完了: {len(unique)} 社（重複排除済み）")
    logger.info(f"{'='*50}")

    # 企業詳細情報の補完（オプション）
    if enrich:
        logger.info(f"\n{'='*50}")
        logger.info(f"  企業詳細情報を取得中（{len(unique)} 社）...")
        logger.info(f"{'='*50}")
        unique = enrich_companies(unique, delay=enrich_delay)

    if output_path is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = f"companies_{keyword}_{ts}.csv"

    save_to_csv(unique, output_path)
    return unique


# ────────────────────────────────────────────────────────
# CLI エントリポイント
# ────────────────────────────────────────────────────────
if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="求人サイト企業リスト作成ツール",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用例:
  # 全サイトでエンジニアを検索
  python scraper.py エンジニア

  # マイナビとGreenだけで営業を検索
  python scraper.py 営業 --sites mynavi green

  # ページ数・間隔・出力先を指定
  python scraper.py ITエンジニア --pages 5 --delay 3.0 --output result.csv

対応サイトキー:
  mynavi   → マイナビ転職
  recruit  → リクルートダイレクトスカウト
  indeed   → Indeed Japan
  green    → Green
        """,
    )
    parser.add_argument("keyword", help="検索キーワード（例: エンジニア）")
    parser.add_argument(
        "--sites", nargs="+",
        default=list(SCRAPERS.keys()),
        choices=list(SCRAPERS.keys()),
        help="対象サイト（スペース区切りで複数指定可、デフォルト: 全サイト）",
    )
    parser.add_argument("--pages", type=int, default=3, help="1サイトあたりの最大ページ数 (デフォルト: 3)")
    parser.add_argument("--delay", type=float, default=2.5, help="リクエスト間隔・秒 (デフォルト: 2.5)")
    parser.add_argument("--output", default=None, help="CSV 出力先パス")
    parser.add_argument(
        "--debug", action="store_true",
        help="取得した HTML を debug_*.html に保存してセレクタ調査に使う",
    )
    parser.add_argument(
        "--enrich", action="store_true",
        help="公式HP・資本金・電話・住所・事業内容を追加取得してCSVに出力する",
    )
    parser.add_argument(
        "--enrich-delay", type=float, default=1.5,
        help="企業情報取得時のリクエスト間隔・秒 (デフォルト: 1.5)",
    )
    args = parser.parse_args()

    run(
        keyword=args.keyword,
        sites=args.sites,
        max_pages=args.pages,
        delay=args.delay,
        output_path=args.output,
        debug=args.debug,
        enrich=args.enrich,
        enrich_delay=args.enrich_delay,
    )
