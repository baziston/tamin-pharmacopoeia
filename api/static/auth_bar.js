(function () {
  "use strict";

  function renderBar(user) {
    if (document.getElementById("tamin-topbar")) return;

    var style = document.createElement("style");
    style.textContent =
      ".tamin-topbar{position:sticky;top:0;z-index:50;display:flex;flex-wrap:wrap;" +
      "align-items:center;justify-content:space-between;gap:12px;padding:10px 16px;" +
      "background:#ffffff;border-bottom:1px solid #d5dce3;color:#1f2933;" +
      "font-family:Vazirmatn,'Segoe UI',Tahoma,sans-serif;font-size:14px;direction:rtl}" +
      ".tamin-topbar .tb-user{font-weight:600}" +
      ".tamin-topbar .tb-role{color:#5f6b76;font-weight:400;margin-right:8px}" +
      ".tamin-topbar .tb-actions{display:flex;align-items:center;gap:10px}" +
      ".tamin-topbar a.tb-link{color:#0f6b5c;font-weight:600;text-decoration:none;font-size:13px}" +
      ".tamin-topbar button{font:inherit;font-size:13px;font-weight:700;padding:6px 14px;" +
      "border:1px solid #d5dce3;border-radius:8px;background:#eef1f4;color:#1f2933;cursor:pointer}" +
      ".tamin-topbar button:hover{background:#e2e8ee}";
    document.head.appendChild(style);

    var bar = document.createElement("div");
    bar.id = "tamin-topbar";
    bar.className = "tamin-topbar no-print";

    var info = document.createElement("span");
    info.className = "tb-user";
    info.textContent = "کاربر: " + (user.full_name || user.username || "—");
    var role = document.createElement("span");
    role.className = "tb-role";
    role.textContent = "نقش: " + (user.role_label || user.role || "—");
    info.appendChild(role);

    var actions = document.createElement("span");
    actions.className = "tb-actions";
    var dashboardLink = document.createElement("a");
    dashboardLink.className = "tb-link";
    dashboardLink.href = "/dashboard";
    dashboardLink.textContent = "داشبورد";
    actions.appendChild(dashboardLink);
    var reportsLink = document.createElement("a");
    reportsLink.className = "tb-link";
    reportsLink.href = "/reports";
    reportsLink.textContent = "گزارش روزانه";
    actions.appendChild(reportsLink);
    if (user.role === "pharmacist") {
      var auditLink = document.createElement("a");
      auditLink.className = "tb-link";
      auditLink.href = "/audit";
      auditLink.textContent = "ممیزی";
      actions.appendChild(auditLink);
      var usersLink = document.createElement("a");
      usersLink.className = "tb-link";
      usersLink.href = "/users";
      usersLink.textContent = "مدیریت کاربران";
      actions.appendChild(usersLink);
    }

    var logout = document.createElement("button");
    logout.type = "button";
    logout.id = "logout-btn";
    logout.textContent = "خروج";
    logout.addEventListener("click", function () {
      logout.disabled = true;
      fetch("/api/v1/auth/logout", {
        method: "POST",
        credentials: "same-origin"
      })
        .catch(function () { /* حتی در خطای شبکه به صفحهٔ ورود می‌رویم */ })
        .then(function () { window.location.href = "/login"; });
    });
    actions.appendChild(logout);

    bar.appendChild(info);
    bar.appendChild(actions);
    document.body.insertBefore(bar, document.body.firstChild);
  }

  fetch("/api/v1/auth/me", { credentials: "same-origin" })
    .then(function (res) {
      if (res.status === 401) {
        window.location.href = "/login";
        return null;
      }
      return res.json().then(function (data) {
        if (res.ok) renderBar(data);
      });
    })
    .catch(function () { /* صفحه‌های محافظت‌شده خودشان کاربر را به ورود می‌برند */ });
})();
