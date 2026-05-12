# Backend Theme Manager

Backend Theme Manager adds a scoped backend theme engine for Odoo 19 Enterprise.
It supports company defaults, optional per-user switching, a top-bar theme
switcher, and a built-in theme pack.

## Built-In Themes

- Odoo Default
- Glass Wallet
- Midnight Focus
- Executive Graphite
- Soft Aurora
- High Contrast

## Selector Map

These selectors were checked against the Odoo 19 DevEnv source before the first
implementation:

- Backend root and shell: `.o_web_client`, `.o_main_navbar`, `.o_action_manager`,
  `.o_content`, `.o_control_panel`
- Systray extension: `registry.category("systray")`
- Form views: `.o_form_view`, `.o_form_renderer`, `.o_form_sheet_bg`,
  `.o_form_sheet`, `.o_form_statusbar`
- List views: `.o_list_renderer`, `.o_list_table`, `.o_data_row_selected`,
  `.o_group_header`
- X2many fields: `.o_field_x2many`, `.o_field_one2many`, `.o_field_many2many`,
  `.o_x2m_control_panel`, `.o_field_x2many_list_row_add`
- Kanban views: `.o_kanban_renderer`, `.o_kanban_group`, `.o_kanban_record`
- Floating UI: `.modal-content`, `.o-dropdown--menu`, `.dropdown-menu`,
  `.o_popover`, `.o_select_menu_menu`
- Mail/chatter surfaces: `.o-mail-Chatter`, `.o-mail-Thread`,
  `.o-mail-Message`, `.o-mail-Composer`

## Implementation Notes

Choosing Odoo Default removes the active theme classes and returns the backend
to standard Odoo styling. Other themes are applied through `bt-theme-*` classes
and CSS custom properties, so new themes can be added mostly by defining a new
theme record and a matching token block.

