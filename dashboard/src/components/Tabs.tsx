/** 접근성 있는 탭 막대: 방향키로 이동, 비활성 탭은 이유를 툴팁으로, 오른쪽에 개수 배지.
 *  탭이 화면보다 넓으면 가로로 스크롤된다. 고른 탭은 늘 보이는 자리로 옮기고, 가려진 쪽 가장자리는 흐리게 해 탭이 더 있다는 걸 보인다
 *  (ui-pattern-atlas: scrollable-tabs, scroll-shadows). */
import { useEffect, useRef, useState } from "react";

export interface TabDef { key: string; label: string; badge?: string | number; disabled?: boolean; hint?: string }

export function TabBar({ tabs, active, onChange, label }: { tabs: TabDef[]; active: string; onChange: (k: string) => void; label: string }) {
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const list = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState({ start: false, end: false });
  const enabled = tabs.map((t, i) => (t.disabled ? -1 : i)).filter((i) => i >= 0);

  const measure = () => {
    const el = list.current;
    if (!el) return;
    const start = el.scrollLeft > 1, end = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
    setMore((p) => (p.start === start && p.end === end ? p : { start, end }));
  };
  useEffect(() => {
    addEventListener("resize", measure);
    return () => removeEventListener("resize", measure);
  }, []);
  useEffect(measure); // 결과가 오면 배지가 붙어 탭 너비가 바뀐다. 값이 같으면 다시 그리지 않는다
  // 주소로 바로 연 탭(?tab=news)이 모바일에서 화면 밖에 있으면 어느 탭을 보고 있는지 알 수 없다.
  // scrollIntoView 는 페이지까지 세로로 움직이니 탭 막대만 옆으로 민다 (흐린 가장자리에 걸리지 않게 32px 더)
  useEffect(() => {
    const el = list.current, tab = refs.current[tabs.findIndex((t) => t.key === active)];
    if (el && tab) {
      const b = el.getBoundingClientRect(), t = tab.getBoundingClientRect(), pad = 32;
      if (t.left < b.left) el.scrollLeft += t.left - b.left - pad;
      else if (t.right > b.right) el.scrollLeft += t.right - b.right + pad;
    }
  }, [active]);

  const move = (from: number, dir: 1 | -1) => {
    const pos = enabled.indexOf(from);
    const next = enabled[(pos + dir + enabled.length) % enabled.length];
    refs.current[next]?.focus();
    onChange(tabs[next].key);
  };
  return (
    <nav className="tabbar" aria-label={label}>
      <div role="tablist" aria-label={label} ref={list} onScroll={measure} data-more-start={more.start || undefined} data-more-end={more.end || undefined}>
        {tabs.map((t, i) => (
          <button key={t.key} ref={(el) => { refs.current[i] = el; }} role="tab" id={`tab-${t.key}`} aria-controls={`panel-${t.key}`}
                  aria-selected={active === t.key} aria-disabled={t.disabled || undefined} tabIndex={active === t.key ? 0 : -1}
                  title={t.disabled ? t.hint : undefined} className={active === t.key ? "on" : ""}
                  onClick={() => !t.disabled && onChange(t.key)}
                  onKeyDown={(e) => {
                    if (e.key === "ArrowRight") { e.preventDefault(); move(i, 1); }
                    else if (e.key === "ArrowLeft") { e.preventDefault(); move(i, -1); }
                    else if (e.key === "Home") { e.preventDefault(); refs.current[enabled[0]]?.focus(); onChange(tabs[enabled[0]].key); }
                    else if (e.key === "End") { e.preventDefault(); const last = enabled[enabled.length - 1]; refs.current[last]?.focus(); onChange(tabs[last].key); }
                  }}>
            {t.label}
            {t.badge !== undefined && t.badge !== "" && <span className="badge">{t.badge}</span>}
          </button>
        ))}
      </div>
    </nav>
  );
}
