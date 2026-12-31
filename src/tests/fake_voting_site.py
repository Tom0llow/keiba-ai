"""Serve a small voting site on 127.0.0.1 that can be told to misbehave.

It is written for these tests. It only shares the names and texts that the purchase looks for
with the real site, and it counts what it receives.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

NUMBERS = {"inetid": "ZX81QW90", "i": "73519264", "p": "8642", "r": "9753"}
DEPOSIT_YEN = 987_600
RECEIPT_NUMBER = "0417"
QUESTION = (
    "投票内容と金額を送信してもよろしいですか? 投票成立後は取消・変更は出来ません。"
    "※ 加入者番号、暗証番号及びP-ARS番号も併せて送信します。"
)

# The real site shows these in full width; the source names them to stay readable.
_FULL_WIDTH = {"%L%": "\uff08", "%R%": "\uff09", "%C%": "\uff1a", "%D%": "\uff0d"}
_SIGN_IN = """<!doctype html><meta charset="utf-8"><title>fake</title>
<form name="f" method="post" action="{action}">{fields}</form>
<img src="/slow.gif" alt=""><!-- Until it has loaded, the page ignores its button. -->
<a href="#" title="{title}" onclick="if(document.readyState==='complete')document.f.submit();return false">go</a>"""

_VOTE = """<!doctype html><meta charset="utf-8"><title>fake</title>
<style>[hidden]{display:none!important}
  /* The message moves in from outside the window, so its button cannot be pressed at once. */
  #dialog{position:fixed;top:20px;animation:in .6s} @keyframes in{from{top:-400px}}</style>
<div id="menu" hidden><button ui-sref="bet.basic" onclick="openForm()">通常</button>
  <a href="#" onclick="ask('ログアウトしますか?', bye);return false">ログアウト</a></div>
<div id="notice" class="announce" hidden><button ui-sref="home" onclick="home()">OK</button></div>
<div id="form" hidden>
  <a ui-sref="home" href="#" onclick="leave();return false">投票メニュー</a>
  <button class="btn-vote-list" onclick="openList()">購入予定リスト<div class="badge" hidden></div></button>
  <div class="places"></div><div class="races"></div>
  <select id="bet-basic-type" onchange="drawHorses()">
    <option>単勝</option><option>複勝</option><option>馬連</option><option>ワイド</option>
    <option>３連複</option></select>
  <span id="method-box"></span><div id="horses"></div>
  <div class="selection-match"><strong>0</strong>件</div>
  <div class="selection-amount"><input maxlength="4"></div>
  <button ng-click="vm.onSet()" onclick="setBet()">セット</button></div>
<div id="list" class="ipat-vote-list-inner" hidden></div>
<div id="dialog" role="dialog" hidden><p class="dialog-body-contents"></p>
  <button class="btn-ok">OK</button></div>
<script>
const S = __SCENARIO__; let bets = S.leftover ? [["単勝", [1], 1]] : [], race = 0, presses = 0;
const $ = q => document.querySelector(q), $$ = q => [...document.querySelectorAll(q)];
const show = id => { for (const x of ["menu", "notice", "form"]) $("#" + x).hidden = x !== id; };
function ask(text, then) { $("#dialog p").textContent = text; $("#dialog").hidden = false;
  // A closing message loses its text first and disappears a moment later.
  $("#dialog button").onclick = () => { if (!S.keeps_text) $("#dialog p").textContent = "";
    setTimeout(() => { if (!$("#dialog p").textContent) $("#dialog").hidden = true; }, 150);
    then && then(); }; }
function home() { show("menu"); if (S.message_at_once) ask(S.message_at_once); if (S.no_deposit) ask("投票の前に「入金指示」を行ってください。"); }
function leave() { bets.length ? ask("購入予定リストの内容をすべて破棄して投票メニュー画面に戻ります。",
  () => { bets = []; show("menu"); }) : show("menu"); }
function bye() { fetch("/bye", {method: "POST", body: ""}); document.body.innerHTML = "ご利用ありがとうございました。"; }
function openForm() { show("form"); if (S.popup) window.open("about:blank"); if (S.native_dialog) alert("maintenance");
  if (S.message) ask(S.message);
  $(".places").innerHTML = S.places.map(p =>
    `<button onclick="openRaces()"><div class="place-name"><span>${p}</span></div></button>`).join(""); }
function openRaces() { $(".races").innerHTML = [1, 10, 11].map(n =>
    `<button ${n === 11 && S.closed ? "disabled" : ""} onclick="race=${n};setTimeout(drawHorses, 300)">` +
    `<div class="race-no"><span class="text">${n}</span>R</div></button>`).join(""); }
function drawHorses() {
  $("#method-box").innerHTML = $("#bet-basic-type").selectedIndex < 2 ? "" :
    `<select id="bet-basic-method"><option>通常</option><option ${S.box ? "selected" : ""}>ボックス</option></select>`;
  $("#horses").innerHTML = [...Array(12).keys()].map(k => k + 1).map(n =>
    `<label for="no${n}"><input type="checkbox" id="no${n}" onchange="count()" ` +
    `${S.scratched === n ? "disabled" : ""}><span>${n}</span></label>`).join("");
  $(".selection-amount input").value = ""; count(); }
function count() { $(".selection-match strong").textContent = $$("#horses input:checked").length ? 1 : 0; }
function setBet() { const t = $("#bet-basic-type");
  bets.push([t.value, $$("#horses input:checked").map(x => +x.id.slice(2)),
             +$(".selection-amount input").value * (S.tampered ? 2 : 1)]); drawHorses();
  setTimeout(() => { $(".badge").hidden = false; $(".badge").textContent = bets.length; }, 100); }
const yen = () => bets.reduce((sum, b) => sum + b[2] * 100, 0);
const pad = b => b[1].map(n => `<span class="set-heading">${String(n).padStart(2, "0")}</span>`).join("%D%");
const label = b => `${S.places[0].slice(0, 2)}%L%土%R%<span>11R</span><span>${b[0]}</span>`;
function openList() { const box = $("#list"); box.hidden = false; box.innerHTML =
  '<table><tr><td class="total"><span class="number">0</span></td></tr></table>'; setTimeout(drawList, 100); }
function drawList() { const box = $("#list"); box.innerHTML =
  `<div class="amount-limit">${S.deposit.toLocaleString()}円</div>
   <button onclick="$('#list').hidden=true">閉じる</button>
   <a href="#" onclick="ask('投票内容を全て削除します。よろしいですか?',()=>{bets=[];openList()});return false">全て削除</a>
   <table><tbody>${bets.map(b => `<tr><td class="situation"><img src="${S.closed_line ? "/icon-betresult-deadline.gif" : "data:,"}" alt=""></td>
   <td class="vote-content">${label(b)}<div>締切時刻%C%<time>${S.close}</time></div></td>
   <td><div class="horse-combi-list">${pad(b)}</div></td>
   <td class="amount"><input value="${b[2]}"></td></tr>`).join("") ||
   "<tr><td>投票内容がありません。</td></tr>"}
   <tr><td class="total">合計金額%C%<span class="number">${yen().toLocaleString()}</span>円</td></tr>
   <tr><td class="total">${S.no_total_field ? "" : `<input id="total" ng-model="vm.cAmountTotal"
   oninput="S.forgets_total && setTimeout(() => { this.value = ''; }, 20)">`}</td></tr>
   </tbody></table><button onclick="buy()" ${S.no_button ? "disabled" : ""}>購入する</button>`; }
function buy() { if (S.alert_at_buy) alert("maintenance"); if (S.popup_at_buy) window.open("about:blank");
  if (+$("#total").value !== yen()) return ask("合計金額の入力に誤りがあります。");
  if (S.sells_at_once) return send();
  setTimeout(() => ask(S.question, send), S.question_delay); }
async function send() { $("#list").insertAdjacentHTML("beforeend", '<div class="ipat-loading">...</div>');
  presses += 1; let reply; try { reply = await (await fetch("/send",
    {method: "POST", body: JSON.stringify({press: presses, yen: yen(), bets})})).json(); }
  catch { reply = {answer: "lost"}; }
  if (S.hangs_after_sale) for (;;) {}
  $(".ipat-loading").remove(); const answer = reply.answer;
  if (answer === "lost") return ask("通信異常が発生しました。投票履歴にて、投票が受け付けられているか確認してください。");
  if (answer === "none") return ask("投票内容はすべて受け付けられませんでした。");
  // The numbers come before the lines, and the numbers do not show that a bet was refused.
  const part = answer === "part";
  $("#list").innerHTML = `<h2>お客様の投票を受け付けました。</h2>受付番号%C%${S.receipt} 受付組数%C%${bets.length}
   購入金額%C%${yen().toLocaleString()}円<div class="amount-limit">${S.deposit.toLocaleString()}円</div>
   <table><tbody></tbody></table>`;
  // The new deposit follows the receipt.
  setTimeout(() => { $("#list .amount-limit").textContent = reply.deposit.toLocaleString() + "円"; },
    S.deposit_delay);
  setTimeout(() => { $("#list tbody").innerHTML = bets.map((b, k) => `<tr><td class="situation">${k + 1}` +
   `${part && k === 0 ? '<img src="data:," alt="締切">' : ""}</td>` +
   `<td class="vote-content">${label(b)}</td></tr>`).join(""); }, S.receipt_delay); }
home(); if (S.late_notice) setTimeout(() => show("notice"), 150);
</script>"""


class FakeVotingSite(ThreadingHTTPServer):
    """Remember what arrived and how to behave.

    Attributes:
        scenario: Values that replace the defaults of the voting page.
        answer: Reply to a sent list: ``ok``, ``part``, ``none``, ``lost`` (the connection ends
            without an answer), ``lost once`` or ``never`` (the connection stays open).
        answer_seconds: Time the site takes to sell.
        accepts_inet_id: Whether the first page leads on; otherwise it comes again.
        accepts_numbers: Whether signing in works; otherwise the form comes again.
        typed: Every sign-in form that arrived.
        sent: Every purchase list that arrived, with the number of the press of OK.
        signed_out: Number of sessions that were ended by the menu.
    """

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.scenario: dict[str, object] = {}
        self.answer = "ok"
        self.answer_seconds = 0.4
        self.member_page_url = "/member"
        self.accepts_inet_id = True
        self.accepts_numbers = True
        self.typed: list[dict[str, str]] = []
        self.sent: list[dict[str, object]] = []
        self.signed_out = 0

    @property
    def url(self) -> str:
        """Return the address of the first sign-in page."""
        return f"http://127.0.0.1:{self.server_port}/"


class _Handler(BaseHTTPRequestHandler):
    server: FakeVotingSite
    # With kept connections Chrome repeats a request whose connection ends without an answer.
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        if self.path == "/":
            self._sign_in("/inet", "ログイン", ("inetid",))
        elif self.path == "/slow.gif":
            time.sleep(0.3)
            self._reply("")
        elif self.path == "/member":
            self._sign_in("/vote", "ネット投票メニューへ", ("i", "p", "r"))
        else:
            self._reply("", status=404)

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        path = urlsplit(self.path).path
        if path == "/bye":
            self.server.signed_out += 1
            self._reply("")
            return
        if path == "/send":
            sent = json.loads(body)
            self.server.sent.append(sent)
            first = len(self.server.sent) == 1
            if self.server.answer == "lost" or (self.server.answer == "lost once" and first):
                self.close_connection = True
                return
            if self.server.answer == "never":
                self.rfile.read(1)
                return
            answer = self.server.answer.removesuffix(" once").replace("lost", "ok")
            time.sleep(self.server.answer_seconds)
            # Every copy that arrived was sold.
            deposit = self.server.scenario.get("deposit", DEPOSIT_YEN)
            assert isinstance(deposit, int)
            deposit -= sent["yen"] * len(self.server.sent)
            self._reply(json.dumps({"answer": answer, "deposit": deposit}))
            return
        self.server.typed.append({name: values[0] for name, values in parse_qs(body).items()})
        if path == "/inet":
            self.send_response(303)
            accepted = self.server.accepts_inet_id
            self.send_header("Location", self.server.member_page_url if accepted else "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not self.server.accepts_numbers:
            self._sign_in("/vote", "ネット投票メニューへ", ("i", "p", "r"))
            return
        scenario = {
            "places": ["小倉\uff08土\uff09", "小倉\uff08日\uff09"],
            "close": "16:09",
            "deposit": DEPOSIT_YEN,
            "receipt": RECEIPT_NUMBER,
            "question": QUESTION,
            "question_delay": 100,
            "receipt_delay": 300,
            "deposit_delay": 800,
            **self.server.scenario,
        }
        page = _VOTE.replace("__SCENARIO__", json.dumps(scenario))
        for name, character in _FULL_WIDTH.items():
            page = page.replace(name, character)
        self._reply(page)

    def _sign_in(self, action: str, title: str, names: tuple[str, ...]) -> None:
        fields = "".join(f'<input name="{name}">' for name in names)
        self._reply(_SIGN_IN.format(action=action, title=title, fields=fields))

    def _reply(self, text: str, status: int = 200) -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        return


@contextmanager
def serve_fake_voting_site() -> Iterator[FakeVotingSite]:
    """Run the site until the block ends."""
    site = FakeVotingSite()
    thread = threading.Thread(target=site.serve_forever, daemon=True)
    thread.start()
    try:
        yield site
    finally:
        site.shutdown()
        site.server_close()
        thread.join()
