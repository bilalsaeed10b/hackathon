import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { session } from "@web/session";
import { reactive } from "@odoo/owl";

const serviceRegistry = registry.category("services");

const DEFAULT_THEME_KEY = "odoo_default";

const THEME_FLAG_CLASSES = [
    "bt-theme-active",
    "bt-theme-glass-effects",
    "bt-theme-decorative-bg",
    "bt-theme-compact-x2many",
    "bt-theme-reduced-transparency",
];

const BACKGROUND_STYLE_KEYS = ["solid", "soft_gradient", "mesh_glow", "subtle_grid"];

function getThemeRoots() {
    return [
        document.documentElement,
        document.body,
        document.querySelector(".o_web_client"),
    ].filter(Boolean);
}

function removeThemeClasses(el) {
    for (const className of [...el.classList]) {
        if (className.startsWith("bt-theme-")) {
            el.classList.remove(className);
        }
    }
}

function copyPayloadIntoState(state, payload = {}) {
    const settings = payload.settings || {};
    state.allowUserSwitching = !!payload.allowUserSwitching;
    state.mode = payload.mode || "company_default";
    state.currentThemeKey = payload.currentThemeKey || DEFAULT_THEME_KEY;
    state.userThemeKey = payload.userThemeKey || false;
    state.companyThemeKey = payload.companyThemeKey || false;
    state.defaultThemeKey = payload.defaultThemeKey || DEFAULT_THEME_KEY;
    state.settings.glassEffects = settings.glassEffects !== false;
    state.settings.decorativeBackgrounds = settings.decorativeBackgrounds !== false;
    state.settings.backgroundStyle = settings.backgroundStyle || "theme_default";
    state.settings.compactX2many = settings.compactX2many !== false;
    state.settings.reducedTransparency = !!settings.reducedTransparency;
    state.themes = payload.themes || [];
}

export const backendThemeService = {
    dependencies: ["orm", "notification"],
    start(env, { orm, notification }) {
        const state = reactive({
            allowUserSwitching: false,
            mode: "company_default",
            currentThemeKey: DEFAULT_THEME_KEY,
            userThemeKey: false,
            companyThemeKey: false,
            defaultThemeKey: DEFAULT_THEME_KEY,
            settings: {
                glassEffects: true,
                decorativeBackgrounds: true,
                backgroundStyle: "theme_default",
                compactX2many: true,
                reducedTransparency: false,
            },
            themes: [],
        });

        copyPayloadIntoState(state, session.backend_theme_manager || {});

        function applyTheme() {
            const key = state.currentThemeKey || DEFAULT_THEME_KEY;
            for (const root of getThemeRoots()) {
                removeThemeClasses(root);
                root.dataset.backendTheme = key;
                if (key === DEFAULT_THEME_KEY) {
                    continue;
                }
                root.classList.add("bt-theme-active", `bt-theme-${key}`);
                if (state.settings.glassEffects) {
                    root.classList.add("bt-theme-glass-effects");
                }
                if (state.settings.decorativeBackgrounds) {
                    root.classList.add("bt-theme-decorative-bg");
                    if (BACKGROUND_STYLE_KEYS.includes(state.settings.backgroundStyle)) {
                        root.classList.add(`bt-theme-bg-${state.settings.backgroundStyle}`);
                    }
                }
                if (state.settings.compactX2many) {
                    root.classList.add("bt-theme-compact-x2many");
                }
                if (state.settings.reducedTransparency) {
                    root.classList.add("bt-theme-reduced-transparency");
                }
            }
        }

        function observeWebClientRoot() {
            if (!document.body) {
                return;
            }
            const observer = new MutationObserver(() => applyTheme());
            observer.observe(document.body, { childList: true, subtree: true });
        }

        if (document.readyState === "loading") {
            browser.addEventListener("DOMContentLoaded", () => {
                applyTheme();
                observeWebClientRoot();
            });
        } else {
            applyTheme();
            observeWebClientRoot();
        }
        env.bus.addEventListener("WEB_CLIENT_READY", applyTheme);

        async function refresh() {
            const payload = await orm.call("res.users", "get_backend_theme_payload");
            copyPayloadIntoState(state, payload);
            applyTheme();
            return payload;
        }

        async function saveTheme(themeKey, useCompanyDefault = false) {
            const previousPayload = {
                allowUserSwitching: state.allowUserSwitching,
                mode: state.mode,
                currentThemeKey: state.currentThemeKey,
                userThemeKey: state.userThemeKey,
                companyThemeKey: state.companyThemeKey,
                defaultThemeKey: state.defaultThemeKey,
                settings: { ...state.settings },
                themes: state.themes,
            };

            if (useCompanyDefault) {
                state.mode = "company_default";
                state.currentThemeKey = state.companyThemeKey || state.defaultThemeKey || DEFAULT_THEME_KEY;
            } else {
                state.mode = "custom";
                state.currentThemeKey = themeKey;
            }
            applyTheme();

            try {
                const payload = await orm.call(
                    "res.users",
                    "set_backend_theme",
                    [themeKey || false],
                    { use_company_default: useCompanyDefault }
                );
                copyPayloadIntoState(state, payload);
                applyTheme();
                return payload;
            } catch (error) {
                copyPayloadIntoState(state, previousPayload);
                applyTheme();
                notification.add("The theme could not be saved. Your previous theme was restored.", {
                    type: "danger",
                });
                throw error;
            }
        }

        return {
            state,
            applyTheme,
            refresh,
            setTheme(themeKey) {
                return saveTheme(themeKey, false);
            },
            useCompanyDefault() {
                return saveTheme(false, true);
            },
            get currentTheme() {
                return state.themes.find((theme) => theme.key === state.currentThemeKey);
            },
        };
    },
};

serviceRegistry.add("backend_theme", backendThemeService);
