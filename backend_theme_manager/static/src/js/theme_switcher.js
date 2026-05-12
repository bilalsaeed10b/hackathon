import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component } from "@odoo/owl";

export class BackendThemeSwitcher extends Component {
    static template = "backend_theme_manager.ThemeSwitcher";
    static components = { Dropdown, DropdownItem };
    static props = {};

    setup() {
        this.theme = useService("backend_theme");
    }

    get currentLabel() {
        const current = this.theme.currentTheme;
        if (current) {
            return current.name;
        }
        return "Odoo Default";
    }

    async selectTheme(themeKey) {
        await this.theme.setTheme(themeKey);
    }

    async useCompanyDefault() {
        await this.theme.useCompanyDefault();
    }
}

registry.category("systray").add(
    "backend_theme_manager.ThemeSwitcher",
    {
        Component: BackendThemeSwitcher,
        isDisplayed(env) {
            const service = env.services.backend_theme;
            return !!service?.state.allowUserSwitching && service.state.themes.length > 1;
        },
    },
    { sequence: 25 }
);

