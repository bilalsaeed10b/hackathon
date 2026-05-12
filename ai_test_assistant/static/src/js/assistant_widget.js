import { registry } from "@web/core/registry";
import { rpc } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";

import { Component, useState } from "@odoo/owl";

let messageId = 0;

export class AiTestAssistantWidget extends Component {
    static template = "ai_test_assistant.Widget";
    static props = {};

    setup() {
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = useState({
            open: false,
            running: false,
            listening: false,
            prompt: "",
            lastRunId: false,
            messages: [
                {
                    id: messageId++,
                    author: "assistant",
                    body: "Ready.",
                },
            ],
        });
    }

    toggle() {
        this.state.open = !this.state.open;
    }

    close() {
        this.state.open = false;
    }

    onKeydown(ev) {
        if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) {
            ev.preventDefault();
            this.runScenario();
        }
    }

    async runScenario() {
        const prompt = (this.state.prompt || "").trim();
        if (!prompt || this.state.running) {
            return;
        }

        this._addMessage("user", prompt);
        this.state.prompt = "";
        this.state.running = true;

        try {
            const result = await rpc("/ai_test_assistant/run", {
                prompt,
                ui_context: this._collectContext(),
            });
            this.state.lastRunId = result.run_id || false;
            if (result.ok) {
                this._addMessage("assistant", result.summary || "Done.");
                this.notification.add(result.summary || "Scenario completed.", { type: "success" });
                if (result.client_action) {
                    await this.action.doAction(result.client_action);
                }
            } else {
                this._addMessage("assistant", result.error || "The scenario failed.");
                this.notification.add(result.error || "The scenario failed.", { type: "danger" });
            }
        } catch (error) {
            const message = error.message || "The scenario could not be executed.";
            this._addMessage("assistant", message);
            this.notification.add(message, { type: "danger" });
        } finally {
            this.state.running = false;
        }
    }

    startVoiceInput() {
        const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!Recognition) {
            const message = "Voice input is not supported by this browser.";
            this._addMessage("assistant", message);
            this.notification.add(message, { type: "warning" });
            return;
        }

        if (this.recognition && this.state.listening) {
            this.recognition.stop();
            return;
        }

        this.recognition = new Recognition();
        this.recognition.lang = document.documentElement.lang || navigator.language || "en-US";
        this.recognition.interimResults = false;
        this.recognition.maxAlternatives = 1;

        this.recognition.onstart = () => {
            this.state.listening = true;
        };
        this.recognition.onresult = (event) => {
            const transcript = event.results?.[0]?.[0]?.transcript;
            if (transcript) {
                this.state.prompt = transcript;
            }
        };
        this.recognition.onerror = (event) => {
            const message = event.error ? `Voice input failed: ${event.error}` : "Voice input failed.";
            this._addMessage("assistant", message);
            this.notification.add(message, { type: "warning" });
        };
        this.recognition.onend = () => {
            this.state.listening = false;
        };
        this.recognition.start();
    }

    openLastRun() {
        if (!this.state.lastRunId) {
            return;
        }
        this.action.doAction({
            type: "ir.actions.act_window",
            name: "AI Test Run",
            res_model: "ai.test.assistant.run",
            res_id: this.state.lastRunId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    _addMessage(author, body) {
        this.state.messages.push({
            id: messageId++,
            author,
            body,
        });
    }

    _collectContext() {
        const text = (selector) => {
            const element = document.querySelector(selector);
            return element?.textContent?.trim() || "";
        };
        const allText = (selector) => {
            return Array.from(document.querySelectorAll(selector))
                .map((element) => element.textContent?.trim())
                .filter(Boolean)
                .slice(-8);
        };
        return {
            href: window.location.href,
            pathname: window.location.pathname,
            hash: window.location.hash,
            title: document.title,
            app: text(".o_menu_brand"),
            heading: text(".o_control_panel .o_breadcrumb, .o_breadcrumb"),
            breadcrumbs: allText(".o_breadcrumb a, .o_breadcrumb .active, .breadcrumb-item"),
        };
    }
}

registry.category("main_components").add("AiTestAssistantWidget", {
    Component: AiTestAssistantWidget,
});
