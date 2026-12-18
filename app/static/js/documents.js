const removePrintCopy = () => document.querySelector(".print-copy")?.remove();
window.addEventListener("afterprint", removePrintCopy);
document.querySelectorAll(".print-button").forEach(button => {
  button.addEventListener("click", () => {
    removePrintCopy();
    const sheet = button.closest(".print-document").cloneNode(true);
    sheet.querySelector(".print-button")?.remove();
    sheet.classList.add("print-copy");
    document.body.append(sheet);
    window.print();
  });
});

// 公開の試算と声かけの見積は同じ計算を使う。支払額の確定はサーバーで行う。
for (const form of document.querySelectorAll("[data-estimate-form]")) {
  const preview = form.querySelector(".estimate-preview");
  const output = preview.querySelector("output");
  const formula = preview.querySelector(".fee-formula");
  const {estimate_hours: hours, hourly, share_percent: share, cap_yen: cap} = form.elements;
  const yen = new Intl.NumberFormat("ja-JP");
  function updateEstimate() {
    const count = hours.value === "" ? Number(form.dataset.defaultHours) : hours.valueAsNumber;
    const rate = hourly ? hourly.valueAsNumber : Number(form.dataset.rate);
    const percent = share.valueAsNumber;
    const limit = cap.value === "" ? null : cap.valueAsNumber;
    const invalid = [hours, hourly, share, cap].find(field => field && !field.validity.valid);
    if (invalid || !Number.isSafeInteger(count * rate * percent)) {
      output.value = hourly ? "入力を確認してください" : "時間・割合・上限額を確認してください";
      if (formula) formula.textContent = invalid?.validationMessage || "数字を小さくしてください。";
      return;
    }
    const fee = Math.floor(count * rate * percent / 100);
    const capped = limit !== null && limit < fee;
    output.value = yen.format(capped ? limit : fee) + "円";
    if (formula) {
      formula.textContent = yen.format(count) + "時間 × " + yen.format(rate) + "円 × " + percent + "%"
        + (capped ? "（月の上限を適用）" : "");
    }
  }
  updateEstimate();
  if (hourly) form.hidden = false;
  preview.hidden = false;
  form.addEventListener("input", updateEstimate);
}
