"""
求人サイト企業リスト作成ツール - Webアプリ
Flask バックエンド
"""

import os
import sys
import csv
import uuid
import queue
import logging
import threading
from datetime import datetime
from pathlib import Path

from flask import Flask, render_template, request, jsonify, send_file, Response

# scraper.py と同じディレクトリを参照
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scraper as scraper_module

app = Flask(__name__)

# ────────────────────────────────────────────
# ジョブ管理
# ────────────────────────────────────────────
jobs: dict = {}   # job_id -> { status, log_queue, companies, csv_path, error }

SITE_OPTIONS = [
    {"key": "mynavi",  "label": "マイナビ転職"},
    {"key": "indeed",  "label": "Indeed Japan"},
    {"key": "green",   "label": "Green"},
]

OUTPUT_DIR = Path("downloads")
OUTPUT_DIR.mkdir(exist_ok=True)


# ────────────────────────────────────────────
# ログハンドラ (キューに流す)
# ────────────────────────────────────────────
class QueueHandler(logging.Handler):
    def __init__(self, q: queue.Queue):
        super().__init__()
        self.q = q

    def emit(self, record):
        msg = self.format(record)
        self.q.put({"type": "log", "message": msg})


# ────────────────────────────────────────────
# スクレイピング スレッド
# ────────────────────────────────────────────
def run_scraper(job_id: str, keyword: str, sites: list, max_pages: int, delay: float):
    job = jobs[job_id]
    q: queue.Queue = job["log_queue"]

    # このスレッド専用のロガーを設定
    thread_logger = logging.getLogger(f"scraper.{job_id}")
    thread_logger.setLevel(logging.INFO)
    handler = QueueHandler(q)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S"))
    thread_logger.addHandler(handler)

    # scraper モジュールのルートロガーにも同じハンドラを追加
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)

    try:
        job["status"] = "running"
        q.put({"type": "log", "message": f"🚀 スクレイピング開始: キーワード='{keyword}' サイト={sites} ページ数={max_pages}"})

        enrich = job.get("enrich", False)
        companies = scraper_module.run(
            keyword=keyword,
            sites=sites,
            max_pages=max_pages,
            delay=delay,
            output_path=None,   # CSV は自前で作る
            enrich=enrich,
            enrich_delay=1.5,
        )

        # CSV 保存
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        csv_filename = f"companies_{keyword}_{ts}.csv"
        csv_path = OUTPUT_DIR / csv_filename

        fieldnames = ["企業名", "URL", "掲載サイト", "取得日時"]
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for c in companies:
                writer.writerow({
                    "企業名": c.name,
                    "URL": c.url,
                    "掲載サイト": c.source_site,
                    "取得日時": c.fetched_at,
                })

        job["companies"] = [
            {"name": c.name, "url": c.url, "source": c.source_site}
            for c in companies
        ]
        job["csv_path"] = str(csv_path)
        job["csv_filename"] = csv_filename
        job["status"] = "done"
        q.put({"type": "done", "count": len(companies), "filename": csv_filename})

    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)
        q.put({"type": "error", "message": str(e)})
    finally:
        root_logger.removeHandler(handler)


# ────────────────────────────────────────────
# ルート
# ────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html", sites=SITE_OPTIONS)


@app.route("/api/start", methods=["POST"])
def start():
    data = request.json
    keyword  = (data.get("keyword") or "").strip()
    sites    = data.get("sites") or []
    max_pages = int(data.get("max_pages") or 3)
    delay    = float(data.get("delay") or 2.5)
    enrich   = bool(data.get("enrich", False))

    if not keyword:
        return jsonify({"error": "キーワードを入力してください"}), 400
    if not sites:
        return jsonify({"error": "サイトを1つ以上選択してください"}), 400

    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "status": "pending",
        "log_queue": queue.Queue(),
        "companies": [],
        "csv_path": None,
        "csv_filename": None,
        "error": None,
        "enrich": enrich,
    }

    t = threading.Thread(
        target=run_scraper,
        args=(job_id, keyword, sites, max_pages, delay),
        daemon=True,
    )
    t.start()
    return jsonify({"job_id": job_id})


@app.route("/api/stream/<job_id>")
def stream(job_id):
    """SSE でログをリアルタイム配信"""
    if job_id not in jobs:
        return jsonify({"error": "job not found"}), 404

    def generate():
        q: queue.Queue = jobs[job_id]["log_queue"]
        while True:
            try:
                msg = q.get(timeout=30)
                import json
                yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                if msg["type"] in ("done", "error"):
                    break
            except queue.Empty:
                yield "data: {\"type\":\"ping\"}\n\n"

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/results/<job_id>")
def results(job_id):
    if job_id not in jobs:
        return jsonify({"error": "job not found"}), 404
    job = jobs[job_id]
    return jsonify({"companies": job.get("companies", [])})


@app.route("/api/download/<job_id>")
def download(job_id):
    if job_id not in jobs:
        return jsonify({"error": "job not found"}), 404
    job = jobs[job_id]
    if not job["csv_path"]:
        return jsonify({"error": "CSV がまだ生成されていません"}), 400
    return send_file(
        job["csv_path"],
        as_attachment=True,
        download_name=job["csv_filename"],
        mimetype="text/csv",
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(debug=False, host="0.0.0.0", port=port, threaded=True, use_reloader=False)
