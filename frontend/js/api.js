const studyHubAPI = (() => {
  const API_BASE = "/api";

  async function request(endpoint, options = {}) {
    const config = {
      credentials: "include",
      headers: {
        "Content-Type": "application/json"
      },
      ...options
    };

    if (config.body && typeof config.body !== "string") {
      config.body = JSON.stringify(config.body);
    }

    const response = await fetch(`${API_BASE}${endpoint}`, config);

    let payload = null;
    try {
      payload = await response.json();
    } catch (error) {
      payload = {};
    }

    if (!response.ok) {
      throw new Error(payload.error || "Request failed");
    }

    return payload;
  }

  return {
    async register(data) {
      return request("/register", { method: "POST", body: data });
    },

    async login(data) {
      return request("/login", { method: "POST", body: data });
    },

    async logout() {
      return request("/logout", { method: "POST" });
    },

    async saveOnboarding(data) {
      return request("/onboarding", { method: "POST", body: data });
    },

    async getCurrentUser() {
      return request("/me");
    },

    async getDashboard() {
      return request("/dashboard");
    },

    async getEducationCatalog() {
      return request("/education/catalog");
    },

    async getAcademicTerms(courseId, branchId = "") {
      const params = new URLSearchParams({ course_id: courseId, branch_id: branchId });
      return request(`/education/terms?${params}`);
    },

    async getEducationSubjects(termId) {
      return request(`/education/subjects?term_id=${encodeURIComponent(termId)}`);
    },

    async getMaterials(filters = {}) {
      const params = new URLSearchParams();
      Object.entries(filters).forEach(([key, value]) => {
        if (value) params.set(key, value);
      });
      return request(`/education/materials?${params}`);
    },

    async updateProfile(data) {
      return request("/profile", { method: "POST", body: data });
    },

    async toggleBookmark(materialId) {
      return request(`/materials/${encodeURIComponent(materialId)}/bookmark`, { method: "POST" });
    },

    async getMaterial(materialId) {
      return request(`/materials/${encodeURIComponent(materialId)}`);
    },

    async listAdminItems(entity) {
      return request(`/admin/${encodeURIComponent(entity)}`);
    },

    async addAdminItem(entity, data) {
      return request(`/admin/${encodeURIComponent(entity)}`, { method: "POST", body: data });
    },

    async updateAdminItem(entity, id, data) {
      if (data instanceof FormData) {
        data.set("id", id);
        const response = await fetch(`${API_BASE}/admin/${encodeURIComponent(entity)}`, {
          method: "PATCH",
          credentials: "include",
          body: data
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.error || "Request failed");
        return payload;
      }
      return request(`/admin/${encodeURIComponent(entity)}`, {
        method: "PATCH",
        body: { ...data, id }
      });
    },

    async removeAdminItem(entity, id) {
      const params = new URLSearchParams({ id });
      return request(`/admin/${encodeURIComponent(entity)}?${params}`, { method: "DELETE" });
    },

    async uploadMaterial(formData) {
      const response = await fetch(`${API_BASE}/admin/materials`, {
        method: "POST",
        credentials: "include",
        body: formData
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || "Resource upload failed");
      return payload;
    },

    async getSubject(subjectId) {
      return request(`/subjects/${subjectId}`);
    },

    async generateNotes(data) {
      return request("/notes/generate", { method: "POST", body: data });
    },

    async getChatSessions() {
      return request("/chat/sessions");
    },

    async sendChatMessage(data) {
      return request("/chat", { method: "POST", body: data });
    },

    async getChatMessages(sessionId) {
      return request(`/chat/${sessionId}/messages`);
    },

    async forgotPassword(data) {
      return request("/forgot-password", { method: "POST", body: data });
    },

    async resetPassword(data) {
      return request("/reset-password", { method: "POST", body: data });
    }
  };
})();