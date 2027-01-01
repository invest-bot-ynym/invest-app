// コピーのボタン（プロンプト・決算の資料・候補の画面。設計 2026-09-25 3-3）と、手順の「いま」を画面の中で進める処理。
// ① navigator.clipboard（HTTPS / localhost だけ）→ ② execCommand("copy")（HTTP の LAN 経由の本命）
// → ③ どちらも駄目なら文字で案内する。JS が無くても本文は見えている。
// 手順（data-steps）の中で data-step-done="n" を持つ物を使うと、n までを済み、次をいまにする。戻しはしない。
(function () {
  "use strict";
  var OK = "✓ コピーしました";
  var NG = "! コピーできません。文を長押しして全部選んでください";
  var NG_UNSEEN = "! コピーできません";    // 写す文が画面に出ていない板（銘柄名）
  function show(result, text, ok) {
    result.textContent = text;
    result.classList.toggle("prompt-copy__result--ok", ok);
    result.classList.toggle("prompt-copy__result--ng", !ok);
  }
  function legacyCopy(textarea) {
    var details = textarea.closest("details");
    if (details) { details.open = true; }    // 閉じた中の欄は選択できない
    var wasReadOnly = textarea.readOnly;
    textarea.readOnly = false;               // iOS Safari は readonly だと選択できない
    textarea.focus();
    textarea.setSelectionRange(0, textarea.value.length);
    var done = false;
    try { done = document.execCommand("copy"); } catch (e) { done = false; }
    textarea.readOnly = wasReadOnly;
    textarea.blur();
    return done;
  }
  function advance(element) {
    var done = Number(element.getAttribute("data-step-done"));
    var steps = element.closest("[data-steps]");
    if (!done || !steps) { return; }
    var now = steps.querySelector("[data-step].is-now");
    if (now && Number(now.getAttribute("data-step")) > done) { return; }
    steps.querySelectorAll("[data-step]").forEach(function (step) {
      var number = Number(step.getAttribute("data-step"));
      step.classList.toggle("is-done", number <= done);
      step.classList.toggle("is-now", number === done + 1);
    });
  }
  document.addEventListener("click", function (event) {
    var link = event.target.closest("a[data-step-done]");
    if (link) { advance(link); return; }
    var button = event.target.closest("[data-copy-target]");
    if (!button) { return; }
    var textarea = document.getElementById(button.getAttribute("data-copy-target"));
    // 1 画面にボタンが複数あるときは、ボタンが結果を出す場所の id を持つ（無ければ画面に 1 つの欄）
    var resultId = button.getAttribute("data-copy-result");
    var result = resultId
      ? document.getElementById(resultId)
      : document.querySelector('[data-section="copy_result"]');
    if (!textarea || !result) { return; }
    var finish = function (ok) {
      show(result, ok ? OK : textarea.classList.contains("sr-only") ? NG_UNSEEN : NG, ok);
      if (ok) { advance(button); }
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(textarea.value).then(function () { finish(true); }, function () { finish(legacyCopy(textarea)); });
    } else {
      finish(legacyCopy(textarea));
    }
  });
})();
