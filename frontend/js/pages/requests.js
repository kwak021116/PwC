// Shared application module: pages/requests.js
(() => {
  "use strict";
  const App = window.ATECH_APP;
  // 요청 상태: 자료 대기(보낸 지 n일) / 받음 / 예전 초안
  App.requestState = function requestState(r) {
    if (r.status === "Received")
      return `<strong>받음</strong><small>${App.esc(App.date(r.received_at))}</small>`;
    if (r.status === "Sent") {
      const days = Math.max(0, Math.floor((Date.now() - new Date(r.sent_at)) / 86400000));
      return `<strong class="waiting">자료 대기 · ${days}일</strong><small>${App.esc(App.date(r.sent_at))} 보냄</small>`;
    }
    return "<strong>보내지 않음</strong><small>예전 초안</small>";
  };

  App.requests = function requests() {
    if (App.state.run?.status !== "Completed") {
      return (
        App.heading("추가자료 요청", "보낸 추가자료 요청과 받은 자료를 추적합니다.") +
        App.notReady()
      );
    }
    return (
      App.heading("추가자료 요청", "보낸 추가자료 요청과 받은 자료를 추적합니다.") +
      /* HTML */ `<section class="panel">
        <div class="table-wrap">
          <table class="request-table">
            <thead>
              <tr>
                <th>대상 거래처 / 검토 항목</th>
                <th>필요 자료 · 사유</th>
                <th>상태</th>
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
                      <td class="request-state">${App.requestState(r)}</td>
                      <td>
                        <div class="actions">
                          <button class="link-button" data-request-case="${App.esc(r.request_id)}">
                            Case 열기</button
                          ><button data-copy="${App.esc(r.request_id)}">요청서 복사</button
                          >${r.status === "Sent"
                            ? `<button data-received="${App.esc(r.request_id)}">자료 받음</button>`
                            : r.status === "Draft"
                              ? `<button data-sent="${App.esc(r.request_id)}">요청</button>`
                              : ""}
                        </div>
                      </td>
                    </tr>`,
                )
                .join("") ||
              '<tr><td colspan="4" class="empty">보낸 추가자료 요청이 없습니다.</td></tr>'}
            </tbody>
          </table>
        </div>
        ${App.pager(App.state.requestPage, App.state.requestTotal, 20, "requests")}
      </section>`
    );
  };
})();
