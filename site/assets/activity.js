"use strict";
(() => {
  const controls = document.querySelector(".activity-controls");
  if (!controls) return;
  const projects = Array.from(document.querySelectorAll(".project-activity"), panel => {
    const rows = Array.from(panel.querySelectorAll("[data-day]")).reverse();
    return {panel, rows, paginate: detailsPager(panel, rows),
      charts: Array.from(panel.querySelectorAll(".activity-graph"))};
  });
  const dates = projects[0].rows.map(row => row.dataset.day);
  const last = dates.at(-1);
  const period = controls.querySelector("#activity-period");
  const units = controls.querySelector(".activity-units");
  const choices = units.querySelectorAll("[data-unit]");
  const buttons = controls.querySelectorAll("[data-range]");
  const caption = document.querySelector("#activity-window");
  const labels = Object.fromEntries(Array.from(document.querySelectorAll(".activity-key [data-state]"),
    node => [node.dataset.state, node.textContent]));
  const dayMs = 86400000;
  const iso = d => d.toISOString().slice(0, 10);
  // The server already assigned the site's calendar day. Do not convert to the viewer's zone.
  function startOf(date, grain) {
    if (grain === "day") return date;
    if (grain === "month") return date.slice(0, 7) + "-01";
    const d = new Date(date);
    d.setUTCDate(d.getUTCDate() - (d.getUTCDay() + 6) % 7);
    return iso(d);
  }
  function shiftMonth(date, offset) {
    const d = new Date(startOf(date, "month"));
    d.setUTCMonth(d.getUTCMonth() + offset);
    return iso(d);
  }
  const shiftDay = (s, n) => iso(new Date(Date.parse(s) + n * dayMs));
  const short = date => date.slice(5).replace("-", "/");
  const interval = (a, b) => a === b ? a : a + " 至 " + (a.slice(0, 4) === b.slice(0, 4) ? b.slice(5) : b);
  let range, selected, unit;
  function chooseUnit(next) {
    unit = next;
    choices.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.unit === unit)));
    draw();
  }
  function choose(next) {
    range = next;
    buttons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.range === range)));
    const single = range === "week" || range === "month";
    period.hidden = !single;
    units.hidden = single;
    if (single) {
      const keys = new Set(dates.map(d => startOf(d, range)));
      period.replaceChildren(...Array.from(keys).reverse().map(key => new Option(
        range === "week" ? interval(key, shiftDay(key, 6)) : key.slice(0, 7).replace("-", " 年 ") + " 月", key)));
    }
    chooseUnit(single ? "day" : (range === "3" || range === "6") ? "week" : "month");
  }

  function detailsPager(panel, rows) {
    const details = panel.querySelector(".activity-details");
    const total = details.querySelector("[data-detail-total]");
    const nav = details.querySelector("[data-detail-controls]");
    const size = nav.querySelector("[data-detail-size]");
    const prev = nav.querySelector("[data-detail-prev]");
    const next = nav.querySelector("[data-detail-next]");
    const status = nav.querySelector("[data-detail-status]");
    let first, last, page;
    function display(index, scroll = false) {
      const count = last - first + 1;
      const limit = Number(size.value);
      const pages = Math.ceil(count / limit);
      page = Math.max(0, Math.min(index, pages - 1));
      // Charts run forward in time, while table rows run newest first.
      const end = last - page * limit;
      rows.forEach((row, i) => { row.hidden = i < Math.max(first, end - limit + 1) || i > end; });
      total.textContent = count + " 天";
      nav.hidden = count <= Number(size.options[0].value);
      status.textContent = (page + 1) + " / " + pages;
      prev.disabled = page === 0;
      next.disabled = page === pages - 1;
      if (scroll && details.getBoundingClientRect().top < 0) details.scrollIntoView({block: "start"});
    }
    prev.addEventListener("click", () => display(page - 1, true));
    next.addEventListener("click", () => display(page + 1, true));
    size.addEventListener("change", () => display(0, true));
    return (start, end) => {
      if (first === start && last === end) return;
      first = start;
      last = end;
      display(0);
    };
  }

  function buckets() {
    const single = !period.hidden;
    const first = single ? period.value : range === "all" ? dates[0] : shiftMonth(last, 1 - Number(range));
    const groups = new Map();
    dates.forEach((date, i) => {
      const visible = single ? startOf(date, range) === first : date >= first;
      if (!visible) return;
      const key = startOf(date, unit);
      if (!groups.has(key)) groups.set(key, {key, indices: []});
      groups.get(key).indices.push(i);
    });
    return Array.from(groups.values(), group => {
      const left = dates[group.indices[0]], right = dates[group.indices.at(-1)];
      const multiYear = dates[0].slice(0, 4) !== last.slice(0, 4) && range === "all";
      const tick = unit !== "month" ? short(left) :
        multiYear ? left.slice(2, 7) : Number(left.slice(5, 7)) + " 月";
      return {...group, left, right, tick, label: interval(left, right)};
    });
  }

  function aggregate(rows, column, group) {
    const cells = group.indices.map(i => rows[i].cells[column + 1]);
    const known = cells.filter(c => c.dataset.state !== "missing");
    if (!known.length) return {value: null, state: "missing"};
    const expected = 1 + (Date.parse(group.right) - Date.parse(group.left)) / dayMs;
    const state = known.length < expected || known.some(c => c.dataset.state === "partial") ? "partial" :
      known.some(c => c.dataset.state === "unknown") ? "unknown" : "complete";
    return {state, value: known.reduce((sum, c) => sum + Number(c.textContent), 0)};
  }

  let updateTicks;
  window.addEventListener("resize", () => updateTicks?.());
  function draw() {
    const groups = buckets();
    const start = groups[0].left, end = groups.at(-1).right;
    const firstIndex = groups[0].indices[0], lastIndex = groups.at(-1).indices.at(-1);
    document.getElementById("activity-coverage").hidden = !projects.some(({rows}) =>
      rows.slice(firstIndex, lastIndex + 1).some(row => row.querySelector('[data-state="unknown"], [data-state="missing"]')));
    const n = groups.reduce((sum, group) => sum + group.indices.length, 0);
    caption.textContent = start + " 至 " + end + " · " + n + " 天有记录";
    const charts = [];
    function show(index) {
      charts.forEach(({bars, data, reading}) => {
        bars[selected]?.setAttribute("aria-pressed", "false");
        bars[index].setAttribute("aria-pressed", "true");
        const item = data[index];
        reading.children[1].textContent = item.value === null ? "—" : item.value.toLocaleString("zh-CN");
        reading.children[2].textContent = groups[index].label + (item.state === "complete" ? "" : " · " + labels[item.state]);
      });
      selected = index;
    }
    projects.forEach(({panel, rows, charts: graphs, paginate}) => {
      panel.querySelector(".activity-graphs").hidden = false;
      paginate(firstIndex, lastIndex);
      graphs.forEach((graph, column) => {
        const axis = graph.querySelector(".activity-axis");
        const plot = graph.querySelector(".activity-bars");
        const reading = graph.querySelector(".activity-reading");
        const data = groups.map(g => aggregate(rows, column, g));
        const peak = Math.max(1, ...data.map(d => d.value || 0));
        const step = peak < 20 ? 2 : Math.max(10, 10 ** Math.floor(Math.log10(peak)) / 2);
        const scale = Math.ceil(peak / step) * step;
        axis.replaceChildren(...[scale, scale / 2, 0].map(v => {
          const node = document.createElement("span");
          node.textContent = v;
          return node;
        }));
        const bars = groups.map((group, i) => {
          const {value, state} = data[i];
          const bar = document.createElement("button");
          bar.type = "button";
          bar.className = "activity-bar " + state + (value === 0 ? " zero" : "");
          bar.setAttribute("aria-pressed", "false");
          bar.setAttribute("aria-label", group.label + " · " + (value ?? "—") + " · " + labels[state]);
          bar.style.setProperty("--height", (value || 0) / scale * 100 + "%");
          bar.tabIndex = i === groups.length - 1 ? 0 : -1;
          bar.addEventListener("click", () => show(i));
          bar.addEventListener("focus", () => show(i));
          bar.addEventListener("pointerenter", e => { if (e.pointerType === "mouse") show(i); });
          bar.addEventListener("keydown", e => {
            if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
              e.preventDefault();
              bars[i + (e.key === "ArrowLeft" ? -1 : 1)]?.focus();
            }
          });
          return bar;
        });
        plot.replaceChildren(...bars);
        charts.push({bars, data, reading});
        plot.parentElement.scrollLeft = plot.parentElement.scrollWidth;
      });
    });
    show(groups.length - 1);
    function ticks() {
      charts.forEach(({bars}) => {
        const width = bars[0].parentElement.offsetWidth;
        const count = Math.min(groups.length - 1, Math.max(1, Math.floor(width / 74)));
        bars.forEach(bar => { delete bar.dataset.tick; });
        for (let i = 0; i <= count; i++) {
          const index = count ? Math.round(i * (groups.length - 1) / count) : 0;
          bars[index].dataset.tick = groups[index].tick;
        }
      });
    }
    updateTicks = ticks;
    ticks();
  }

  buttons.forEach(b => b.addEventListener("click", () => choose(b.dataset.range)));
  period.addEventListener("change", draw);
  choices.forEach(b => b.addEventListener("click", () => chooseUnit(b.dataset.unit)));
  controls.hidden = false;
  choose("month");
})();
