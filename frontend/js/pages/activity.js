// Shared application module: pages/activity.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.activity = function activity() {
    return (
      App.heading(
        "실행 · 검토 이력",
        "선택 실행의 처리와 결정 이력을 확인합니다.",
        App.runPicker(),
      ) +
      (App.state.run && App.state.run.status !== "Completed" ? App.progress() : "") +
      /* HTML */ `<section class="panel">
        <div class="panel-heading"><h2>활동 로그</h2></div>
        ${App.state.activity
          .map(
            (l) =>
              /* HTML */ `<div class="log-entry">
                <small
                  >${App.date(l.occurred_at)}<br />${App.esc(
                    new Date(l.occurred_at).toLocaleTimeString("ko-KR", {
                      timeZone: "Asia/Seoul",
                    }),
                  )}</small
                ><span>${App.esc(l.message)}</span>
              </div>`,
          )
          .join("") || '<p class="muted">조회할 활동이 없습니다.</p>'}
      </section>`
    );
  };
})();
