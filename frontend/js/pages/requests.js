// Shared application module: pages/requests.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  App.requests = function requests() {
    if (App.state.run?.status !== "Completed") {
      return (
        App.heading("추가자료 요청", "요청 초안을 관리하고 외부 발송 사실을 기록합니다.") +
        App.noResults(
          "완료된 검토 결과가 없습니다",
          "결산검토 업로드에서 자료를 등록하고 검토를 진행하세요.",
          '<a href="#upload" class="original-link">결산검토 업로드 →</a>',
        )
      );
    }
    return (
      App.heading("추가자료 요청", "요청 초안을 관리하고 외부 발송 사실을 기록합니다.") +
      /* HTML */ `<section class="panel">
        <div class="table-wrap">
          <table class="request-table">
            <thead>
              <tr>
                <th>대상 거래처 / 검토 항목</th>
                <th>필요 자료 · 사유</th>
                <th aria-label="요청 작업"></th>
              </tr>
            </thead>
            <tbody>
              ${App.state.requests
                .map(
                  (r) =>
                    /* HTML */ `<tr>
                      <td>
                        <strong>${App.esc(r.customer_name || "거래처 확인 필요")}</strong>
                        <small>${App.esc(r.issue || "추가자료 검토")}</small>
                      </td>
                      <td>
                        ${r.required_items.map(App.esc).join(" · ")}<small
                          >${App.esc(r.reason)}</small
                        >
                      </td>
                      <td>
                        <div class="actions">
                          <button class="link-button" data-request-case="${App.esc(r.request_id)}">
                            Case 열기</button
                          ><button data-copy="${App.esc(r.request_id)}">요청서 복사</button
                          ><button
                            data-sent="${App.esc(r.request_id)}"
                            ${r.status === "Sent" ? "disabled" : ""}
                          >
                            발송 기록
                          </button>
                        </div>
                      </td>
                    </tr>`,
                )
                .join("") ||
              '<tr><td colspan="3" class="empty">저장된 요청 초안이 없습니다.</td></tr>'}
            </tbody>
          </table>
        </div>
        ${App.pager(App.state.requestPage, App.state.requestTotal, 20, "requests")}
      </section>`
    );
  };
})();
