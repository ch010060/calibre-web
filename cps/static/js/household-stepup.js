/* eslint-env es2021 */
(function () {
    "use strict";

    const {user, endpoint} = document.currentScript.dataset;
    const {request, t} = window.householdAccess;
    const modal = document.getElementById("pk-reauth");
    // Bootstrap's underlying confirmation must not move focus out of the native dialog.
    modal.addEventListener("focusin", (event) => event.stopPropagation());

    const buttons = [
        "#restart", "#shutdown", "#restart_database", "#perform_update", "#db_submit", "#config_submit",
        "#delete_confirm", "#merge_confirm", "#config_create_kobo_token", "#config_delete_kobo_token",
        "#import_ldap_users", "#domain_allow_submit", "#domain_deny_submit", "[data-target='#restrictModal']",
        "#domain-allow-table .editable", "#domain-deny-table .editable", "#user-table .editable", "#user-table .chk"
    ];
    if (endpoint === "admin.edit_user_table" || endpoint === "admin.edit_mailsettings") {
        buttons.push("#btnConfirmYes-GeneralChangeModal", "#btnConfirmYes-GeneralDeleteModal");
    }
    const clickSelector = buttons.join(",");
    const adminForm = ["admin.edit_user", "admin.new_user", "admin.edit_mailsettings", "admin.edit_scheduledtasks",
        "admin.view_configuration", "admin.db_configuration", "admin.configuration"].includes(endpoint);
    function protectedForm(form) {
        if (form.matches("#db-maintenance dialog form, #library-maintenance dialog form, #orphan-review dialog form")) {
            return true;
        }
        if (form.matches("[data-pk-password]")) {
            // Password changes already have their own confirmation handler.
            if (form.elements.password && form.elements.password.value) return false;
            if (endpoint === "web.profile") {
                return ["name", "email"].some((key) => {
                    const input = form.elements[key];
                    return input && input.defaultValue !== input.value;
                });
            }
        }
        return adminForm && form.matches("form[role=form][method=post i]");
    }

    // Check before legacy jQuery callbacks and ordinary submissions so edits
    // survive cancellation. The server independently enforces every request.
    let busy = false;
    let resume = null;
    async function check(event) {
        const submit = event.type === "submit";
        const target = submit ? event.target : event.target.closest(clickSelector);
        if (!target || resume === target || (submit && !protectedForm(target))) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (busy || modal.open) return;
        busy = true;
        try {
            const state = await request("/status");
            if (String(state.user_id) !== user || state.locked) {
                location.reload();
                return;
            }
            if (!state.verified_recent && !await window.householdReauth()) return;
            if (!target.isConnected) return;
            resume = target;
            if (submit) target.requestSubmit(event.submitter || void 0);
            else target.click();
        } catch (error) {
            window.alert(t("無法確認身分，請重新整理後再試。", "Verification failed. Reload the page and try again."));
        } finally {
            resume = null;
            busy = false;
        }
    }
    document.addEventListener("click", check, true);
    document.addEventListener("submit", check, true);
}());
