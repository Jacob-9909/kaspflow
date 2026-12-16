const integrated = location.pathname === "/paper" || location.pathname.startsWith("/paper/");
const themeStorageKey = integrated ? "kf-theme" : "kaspflow-paper-theme";
const themes = ["system", "light", "dark"];

try {
  const savedTheme = localStorage.getItem(themeStorageKey);
  if (themes.includes(savedTheme)) document.documentElement.dataset.theme = savedTheme;
} catch {
  // Storage can be blocked by browser privacy settings.
}

function chartIndicators(rows) {
  const closes = [];
  let previous, gain, loss, fast, slow, signal;
  const smooth = (value, average, alpha) => average === undefined ? value : average + alpha * (value - average);
  const mean = days => closes.length < days ? null : closes.slice(-days).reduce((total, close) => total + close, 0) / days;
  return rows.map(([day, close]) => {
    if (close === null) return { day, close };
    closes.push(close);
    const count = closes.length;
    if (previous !== undefined) {
      const change = close - previous;
      gain = smooth(Math.max(0, change), gain, 1 / 14);
      loss = smooth(Math.max(0, -change), loss, 1 / 14);
    }
    previous = close;
    fast = smooth(close, fast, 2 / 13);
    slow = smooth(close, slow, 2 / 27);
    const macd = fast - slow;
    if (count >= 26) signal = smooth(macd, signal, 2 / 10);
    return {
      day, close, ma20: mean(20), ma50: mean(50),
      rsi: count >= 15 ? (loss === 0 ? 100 : 100 - 100 / (1 + gain / loss)) : null,
      macd: count >= 34 ? macd - signal : null,
    };
  });
}

function interactiveChart() {
  const data = document.querySelector("#chart-series");
  if (!data) return;
  const series = chartIndicators(JSON.parse(data.textContent));
  const plot = document.querySelector(".plot");
  const tools = document.querySelector(".chart-tools");
  const coverage = document.querySelector(".chart-meta .coverage");
  const input = document.querySelector("#chart-day");
  const values = [...tools.querySelectorAll("[data-value]")];
  const zoomButtons = [...tools.querySelectorAll("[data-zoom]")];
  const lanes = document.querySelector(".indicator-lanes");
  const rsi = lanes.querySelector('[data-indicator="rsi"]');
  const macd = lanes.querySelector('[data-indicator="macd"]');
  const fills = [...plot.querySelectorAll("[data-chart-fill]")];
  const firstMarker = plot.querySelector(".first-decision");
  const cursors = [plot, rsi, macd].map(element => element.querySelector(".chart-cursor"));
  const number = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const money = value => `$${number.format(value)}`;
  const present = Number.isFinite;
  const all = series.length;
  let count = all;
  let start = 0;
  let focus = all - 1;
  const x = index => count === 1 ? 50 : 4 + 92 * index / (count - 1);
  const percent = value => `${value.toFixed(3)}%`;
  const time = (day, label = day) => {
    const element = document.createElement("time");
    element.dateTime = day;
    element.textContent = label;
    return element;
  };

  function showDate(index, pan = true) {
    focus = index;
    if (pan && (focus < start || focus >= start + count)) {
      start = focus < start ? focus : focus - count + 1;
      draw();
    }
    const point = series[focus];
    input.value = focus;
    input.setAttribute("aria-valuetext", point.day);
    for (const element of values) {
      const field = element.dataset.value;
      const value = point[field];
      element.textContent = field === "day" ? value : !present(value) ? "—"
        : field === "rsi" ? value.toFixed(1) : field === "macd" ? value.toFixed(3) : money(value);
    }
    for (const cursor of cursors) {
      cursor.hidden = false;
      cursor.style.left = percent(x(focus - start));
    }
  }

  function draw() {
    const visible = series.slice(start, start + count);
    const indexes = new Map(visible.map(({day}, index) => [day, index]));
    const fillPrices = fills.filter(fill => indexes.has(fill.dataset.day)).map(fill => Number(fill.dataset.price));
    const prices = visible.flatMap(({close, ma20, ma50}) => [close, ma20, ma50]).filter(present).concat(fillPrices);
    const floor = Math.min(...prices), ceiling = Math.max(...prices);
    const padding = Math.max((ceiling - floor) * .13, ceiling * .004);
    const low = Math.max(0, floor - padding), high = ceiling + padding;
    const y = value => 100 * (high - value) / (high - low);
    function points(field, toY) {
      return visible.flatMap((point, i) => present(point[field]) ? [`${x(i)},${toY(point[field])}`] : []).join(" ");
    }
    plot.querySelectorAll(".price-tick").forEach((tick, i) => {
      tick.textContent = money(high - (high - low) * i / 4);
    });
    for (const field of ["close", "ma20", "ma50"]) {
      plot.querySelector(`.series-${field}`).setAttribute("points", points(field, y));
    }
    const dot = plot.querySelector(".close-point");
    if (dot) {
      const index = visible.findIndex(({close}) => close !== null);
      dot.hidden = index < 0;
      if (!dot.hidden) {
        dot.style.setProperty("--x", percent(x(index)));
        dot.style.setProperty("--y", percent(y(visible[index].close)));
      }
    }
    for (const fill of fills) {
      const i = indexes.get(fill.dataset.day);
      fill.hidden = i === undefined;
      if (fill.hidden) continue;
      const position = x(i), slot = Number(fill.dataset.slot);
      const step = position < 22 || position > 78 ? slot : Math.ceil(slot / 2) * (slot % 2 ? 1 : -1);
      fill.style.setProperty("--x", percent(position));
      fill.style.setProperty("--y", percent(y(Number(fill.dataset.price))));
      fill.style.setProperty("--step", step * (position < 50 ? 1 : -1));
    }
    if (firstMarker) {
      const index = indexes.get(plot.dataset.firstDay);
      firstMarker.hidden = index === undefined;
      if (!firstMarker.hidden) firstMarker.style.setProperty("--x", percent(x(index)));
    }
    const labels = [...new Set([0, Math.floor(count / 2), count - 1])].map(index => {
      const day = visible[index].day;
      const tick = time(day, day.slice(5));
      tick.className = "date-tick";
      tick.style.setProperty("--x", percent(x(index)));
      return tick;
    });
    plot.querySelector(".date-axis").replaceChildren(...labels);
    const dates = count === 1 ? [time(visible[0].day)] : [time(visible[0].day), " ~ ", time(visible.at(-1).day)];
    coverage.replaceChildren("차트 기간 ", ...dates, ` · ${count}거래일`);

    const rsiPoints = points("rsi", value => 100 - value);
    rsi.hidden = !rsiPoints;
    rsi.querySelector("polyline").setAttribute("points", rsiPoints);
    const histogram = visible.flatMap(({macd: value}, i) => present(value) ? [{value, x: x(i)}] : []);
    const bound = Math.max(.001, ...histogram.map(({value}) => Math.abs(value)));
    macd.hidden = !histogram.length;
    for (const [selector, sign] of [[".macd-rise", 1], [".macd-fall", -1]]) {
      const bars = histogram.filter(({value}) => sign * value > 0);
      macd.querySelector(selector).setAttribute("d", bars.map(({value, x}) => `M${x} 50V${50 - 42 * value / bound}`).join(" "));
    }
    lanes.hidden = rsi.hidden && macd.hidden;
    zoomButtons.forEach(button => {
      button.disabled = button.dataset.zoom === "in" ? count <= 5 : count === all;
    });
  }

  tools.hidden = false;
  draw();
  showDate(focus, false);
  for (const button of zoomButtons) {
    button.addEventListener("click", () => {
      if (button.dataset.zoom === "reset") count = all;
      else if (button.dataset.zoom === "in") count = Math.max(5, Math.floor(count / 2));
      else count = Math.min(all, count * 2);
      start = Math.max(0, Math.min(all - count, focus - Math.floor(count / 2)));
      draw();
      showDate(focus, false);
    });
  }
  input.addEventListener("input", () => showDate(Number(input.value)));
  for (const track of [plot, rsi, macd]) {
    const pickDate = event => {
      if (event.target.closest("[data-trade]")) return;
      const bounds = track.getBoundingClientRect();
      const fraction = (100 * (event.clientX - bounds.left) / bounds.width - 4) / 92;
      const offset = Math.max(0, Math.min(count - 1, Math.round(fraction * (count - 1))));
      if (focus !== start + offset) showDate(start + offset, false);
    };
    track.addEventListener("pointermove", event => {
      if (event.pointerType === "mouse") pickDate(event);
    });
    track.addEventListener("click", pickDate);
  }
  return (day, pair) => {
    const index = series.findIndex(point => point.day === day);
    if (index >= 0 && pair) {
      const other = series.findIndex(point => point.day === pair);
      if (other >= 0 && (other < start || other >= start + count || index < start || index >= start + count)) {
        count = Math.max(count, Math.abs(other - index) + 1);
        start = Math.min(Math.min(other, index), all - count);
        draw();
      }
    }
    showDate(index < 0 ? all - 1 : index);
  };
}

document.addEventListener("DOMContentLoaded", () => {
  const theme = document.querySelector("#theme");
  theme.value = document.documentElement.dataset.theme ?? "system";
  document.querySelector("#theme-setting").hidden = false;
  theme.addEventListener("change", () => {
    document.documentElement.dataset.theme = theme.value;
    try {
      if (integrated && theme.value === "system") localStorage.removeItem(themeStorageKey);
      else localStorage.setItem(themeStorageKey, theme.value);
    } catch {
      // The selected theme still applies to this page.
    }
  });

  const tradePicker = document.querySelector("#trade-picker");
  const tradeMarkers = document.querySelectorAll("[data-trade]");
  const tradePanels = document.querySelectorAll(".trade-panel");
  const focusChart = interactiveChart();
  const search = document.querySelector(".symbol-search[data-symbol-base]");
  if (search) {
    const input = search.elements.symbol;
    input.addEventListener("input", () => input.setCustomValidity(""));
    search.addEventListener("submit", event => {
      event.preventDefault();
      const symbol = input.value.trim().toUpperCase();
      if (symbol && ![...document.querySelector("#symbol-options").options].some(option => option.value === symbol)) {
        input.setCustomValidity("목록에 있는 종목 코드를 입력하세요.");
        input.reportValidity();
        return;
      }
      location.assign(search.dataset.symbolBase + "/" + encodeURIComponent(symbol));
    });
  }

  const filters = document.querySelector(".trade-filters");
  if (filters) {
    const rows = [...document.querySelectorAll("[data-trade-record]")];
    const feedback = document.querySelector(".trade-filter-count");
    filters.hidden = feedback.hidden = false;
    filters.addEventListener("submit", event => event.preventDefault());
    function filterTrades() {
      const fields = new FormData(filters);
      const from = fields.get("from"), to = fields.get("to");
      if (from && to && from > to) {
        feedback.textContent = "시작일을 종료일과 같거나 더 이르게 선택하세요.";
        return;
      }
      let shown = 0;
      for (const row of rows) {
        row.hidden = !["symbol", "book", "state"].every(key => !fields.get(key) || fields.get(key) === row.dataset[key])
          || Boolean(from && row.dataset.day < from) || Boolean(to && row.dataset.day > to);
        if (!row.hidden) shown++;
      }
      feedback.textContent = shown ? `${shown}개 거래` : "조건에 맞는 거래가 없습니다.";
    }
    filters.addEventListener("change", filterTrades);
    filterTrades();
  }

  function showTrade(id) {
    tradePicker.value = id;
    const current = [...tradeMarkers].find(marker => marker.dataset.trade === id);
    let other;
    for (const panel of tradePanels) {
      if (panel.id !== id) panel.hidden = true;
    }
    document.getElementById(id).hidden = false;
    for (const marker of tradeMarkers) {
      marker.setAttribute("aria-pressed", String(marker.dataset.trade === id));
      const paired = Boolean(current?.dataset.trip && current !== marker && marker.dataset.trip === current.dataset.trip);
      marker.classList.toggle("paired-trade", paired);
      if (paired) other = marker.dataset.day;
    }
    focusChart?.(current?.dataset.day ?? document.querySelector(".plot")?.dataset.latestDay, other);
  }

  tradePicker?.addEventListener("change", () => showTrade(tradePicker.value));
  for (const marker of tradeMarkers) {
    marker.addEventListener("click", () => showTrade(marker.dataset.trade));
  }

  function openLinkedDecision() {
    const target = document.getElementById(location.hash.slice(1));
    if (target?.matches("details[id]")) {
      target.open = true;
      target.querySelector(".role-details").open = true;
      target.querySelector("summary").focus({preventScroll: true});
      target.scrollIntoView({block: "start"});
    } else if (target?.matches(".trade-panel") && tradePicker) {
      showTrade(target.id);
      document.querySelector(".workspace").scrollIntoView({block: "start"});
    }
  }

  for (const link of document.querySelectorAll(".reason-link, .decision-link, .review-trade")) {
    link.addEventListener("click", () => {
      if (location.hash === link.hash) openLinkedDecision();
    });
  }
  window.addEventListener("hashchange", openLinkedDecision);
  openLinkedDecision();
});
