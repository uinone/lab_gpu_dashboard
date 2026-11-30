// 모든 값은 textContent로만 넣는다 (innerHTML 사용 금지 → XSS 방지)
"use strict";

const REFRESH_MS = 5000;

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

function ageText(sec) {
  if (sec === null || sec === undefined) return "수신 기록 없음";
  if (sec < 60) return Math.round(sec) + "초 전";
  if (sec < 3600) return Math.round(sec / 60) + "분 전";
  if (sec < 86400) return Math.round(sec / 3600) + "시간 전";
  return Math.round(sec / 86400) + "일 전";
}

function gib(mib) {
  return mib === null || mib === undefined ? "?" : (mib / 1024).toFixed(1);
}

function meter(ratio, label) {
  const wrap = el("div", "meter");
  const bar = el("div", "meter-bar");
  const fill = el("div", "meter-fill");
  const r = Math.max(0, Math.min(1, ratio || 0));
  fill.style.width = (r * 100).toFixed(1) + "%";
  if (r >= 0.9) fill.classList.add("high");
  bar.appendChild(fill);
  wrap.appendChild(bar);
  wrap.appendChild(el("span", "meter-label", label));
  return wrap;
}

const STATE_LABEL = { online: "온라인", offline: "오프라인", never: "미수신" };

function renderServer(s) {
  const card = el("section", "card state-" + s.state);
  const head = el("div", "card-head");
  head.appendChild(el("h2", null, s.name));
  head.appendChild(el("span", "badge badge-" + s.state, STATE_LABEL[s.state] || s.state));
  head.appendChild(el("span", "muted age", ageText(s.age)));
  card.appendChild(head);

  if (!s.gpus.length) {
    card.appendChild(el("p", "muted empty", s.state === "never" ? "아직 데이터를 받지 못했습니다." : "GPU 정보 없음"));
    return card;
  }

  const table = el("table");
  const thead = el("thead");
  const hr = el("tr");
  ["#", "GPU", "상태", "사용률", "메모리", "온도", "실행 중인 프로그램"].forEach((h) => hr.appendChild(el("th", null, h)));
  thead.appendChild(hr);
  table.appendChild(thead);

  const tbody = el("tbody");
  s.gpus.forEach((g) => {
    const tr = el("tr", g.busy ? "busy" : "idle");
    tr.appendChild(el("td", "num", g.index));
    tr.appendChild(el("td", "gpu-name", g.name || "GPU"));
    const st = el("td");
    st.appendChild(el("span", "pill " + (g.busy ? "pill-busy" : "pill-idle"), g.busy ? "사용 중" : "비어 있음"));
    tr.appendChild(st);

    const u = el("td");
    u.appendChild(meter((g.util || 0) / 100, g.util === null ? "N/A" : g.util + "%"));
    tr.appendChild(u);

    const m = el("td");
    const ratio = g.mem_total ? g.mem_used / g.mem_total : 0;
    m.appendChild(meter(ratio, gib(g.mem_used) + " / " + gib(g.mem_total) + " GiB"));
    tr.appendChild(m);

    tr.appendChild(el("td", "num", g.temp === null ? "–" : g.temp + "°C"));

    const p = el("td", "procs");
    if (!g.procs.length) {
      p.appendChild(el("span", "muted", g.busy ? "(프로세스 정보 없음)" : "–"));
    } else {
      const ul = el("ul");
      g.procs.forEach((pr) => {
        const li = el("li");
        li.appendChild(el("code", null, pr.exe || "(알 수 없음)"));
        li.appendChild(el("span", "muted", " " + (pr.mem === null ? "" : gib(pr.mem) + " GiB") + " · pid " + pr.pid));
        ul.appendChild(li);
      });
      p.appendChild(ul);
    }
    tr.appendChild(p);
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  const scroll = el("div", "table-scroll");
  scroll.appendChild(table);
  card.appendChild(scroll);
  return card;
}

async function refresh() {
  const updated = document.getElementById("updated");
  try {
    const res = await fetch("api/status", { cache: "no-store" });
    if (!res.ok) throw new Error("HTTP " + res.status);
    const data = await res.json();
    const main = document.getElementById("servers");
    main.replaceChildren(...(data.servers.length
      ? data.servers.map(renderServer)
      : [el("p", "muted", "등록된 서버가 없습니다.")]));
    document.getElementById("summary").textContent =
      "비어 있는 GPU " + data.summary.idle + " / 온라인 " + data.summary.gpus;
    updated.textContent = "갱신 " + new Date().toLocaleTimeString("ko-KR");
    updated.classList.remove("error");
  } catch (e) {
    updated.textContent = "갱신 실패: " + e.message;
    updated.classList.add("error");
  }
}

refresh();
setInterval(refresh, REFRESH_MS);
