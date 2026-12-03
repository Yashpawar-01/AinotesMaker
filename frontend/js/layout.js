function renderNavbar(activePage = "dashboard") {
  const navTarget = document.querySelector("[data-nav]");
  if (!navTarget) return;

  const navHTML = `
    <nav class="navbar">
      <div class="nav-inner">
        <a class="nav-brand" href="dashboard.html" aria-label="AI Study Hub dashboard">
          <span class="nav-brand-name">AI STUDY HUB<span>.</span></span>
          <span class="nav-brand-caption">YOUR STUDY, WITH DIRECTION</span>
        </a>

        <div class="nav-links">
          <a class="nav-link ${activePage === "dashboard" ? "active" : ""}" href="dashboard.html">OVERVIEW</a>
          <a class="nav-link ${activePage === "generate" ? "active" : ""}" href="generate.html">AI STUDY TOOLS</a>
          <a class="nav-link ${activePage === "note" ? "active" : ""}" href="dashboard.html">SUBJECTS</a>
          <a class="nav-link admin-nav hidden" href="admin.html">CONTENT ADMIN</a>
          <a class="nav-link nav-logout" href="index.html">LOG OUT <span aria-hidden="true">↗</span></a>
        </div>
      </div>
    </nav>
  `;

  navTarget.innerHTML = navHTML;

  const logoutLink = navTarget.querySelector(".nav-logout");
  if (logoutLink) {
    logoutLink.addEventListener("click", async (event) => {
      event.preventDefault();
      try {
        await studyHubAPI.logout();
      } catch (error) {
        console.error(error);
      }
      window.location.href = "index.html";
    });
  }

  if (typeof studyHubAPI !== "undefined" && activePage !== "admin") {
    studyHubAPI.getCurrentUser().then(({ user }) => {
      if (user.is_admin) {
        const adminLink = navTarget.querySelector(".admin-nav");
        if (adminLink) adminLink.classList.remove("hidden");
      }
    }).catch((error) => {
      if (error.message !== "Unauthorized") console.error(error);
    });
  }
}