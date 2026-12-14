"use strict";
(() => {
  const panel = document.querySelector(".activity-panel");
  if (!panel) return;
  const metric = panel.querySelector("select");
  const rows = Array.from(document.querySelectorAll("[data-day]"));
  const plot = panel.querySelector(".activity-bars");
  const axis = panel.querySelector(".activity-axis");
  const reading = panel.querySelector(".activity-reading");
  const ranges = panel.querySelectorAll("[data-range]");
  let range = 30;
  let selected = 0;
  function draw() {
    rows.forEach((row, i) => { row.hidden = i >= range; });
    const column = Number(metric.value) + 1;
    const label = metric.selectedOptions[0].textContent;
    const days = rows.slice(0, range).map(row => {
      const value = Number(row.cells[column].textContent);
      const date = row.cells[0].textContent;
      const coverage = row.cells[row.cells.length - 1].textContent;
      return {date, value, coverage, state: row.dataset.coverage, link: row.querySelector("a"),
              description: date + " · " + label + " " + (isNaN(value) ? "无数据" : value) + " · " + coverage};
    });
    const peak = Math.max(1, ...days.map(d => d.value || 0));
    const step = Math.pow(10, Math.floor(Math.log10(peak))) / 2;
    const scale = Math.max(2, Math.ceil(peak / Math.max(2, step)) * Math.max(2, step));
    axis.replaceChildren(...[scale, scale / 2, 0].map(v => {
      const node = document.createElement("span");
      node.textContent = v;
      return node;
    }));
    const bars = days.map((day, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "activity-bar " + (isNaN(day.value) ? "missing" : day.state);
      button.setAttribute("aria-label", day.description);
      button.style.setProperty("--height", (day.value || 0) / scale * 100 + "%");
      const intervals = Math.min(days.length - 1, days.length > 60 ? 10 : 4);
      const step = intervals ? (days.length - 1) / intervals : 1;
      if (Math.round(Math.round(i / step) * step) === i) {
        button.dataset.tick = day.date.slice(5, 10).replace("-", "/");
      }
      button.addEventListener("click", () => show(i));
      button.addEventListener("focus", () => show(i));
      button.addEventListener("pointerenter", e => { if (e.pointerType === "mouse") show(i); });
      return button;
    });
    function show(index) {
      selected = index;
      const day = days[index], prev = days[index + 1];
      bars.forEach((bar, i) => bar.setAttribute("aria-pressed", String(i === index)));
      const number = document.createElement("strong");
      number.textContent = isNaN(day.value) ? "—" : day.value.toLocaleString("zh-CN");
      reading.replaceChildren(number, day.date + " · " + day.coverage);
      if (prev && day.state === "complete" && prev.state === "complete" &&
          Number.isFinite(day.value) && Number.isFinite(prev.value)) {
        const diff = day.value - prev.value;
        reading.append(" · 较前日 " + (diff > 0 ? "+" : "") + diff);
      }
      if (day.link) {
        const link = day.link.cloneNode(false);
        link.textContent = "查看当日日报";
        reading.append(link);
      }
    }
    plot.replaceChildren(...bars.slice().reverse());
    show(Math.min(selected, days.length - 1));
    plot.parentElement.scrollLeft = plot.parentElement.scrollWidth;
  }
  ranges.forEach(control => control.addEventListener("click", () => {
    range = Number(control.dataset.range);
    ranges.forEach(b => b.setAttribute("aria-pressed", String(b === control)));
    selected = 0;
    draw();
  }));
  metric.addEventListener("change", draw);
  panel.hidden = false;
  draw();
  new ResizeObserver(() => {
    const bar = plot.querySelector('[aria-pressed="true"]');
    if (bar) plot.parentElement.scrollLeft = bar.offsetLeft - plot.parentElement.clientWidth / 2;
  }).observe(plot.parentElement);
})();
