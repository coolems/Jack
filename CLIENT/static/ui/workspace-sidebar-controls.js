/** Sorting, renaming, and colors for the workspace sidebar. */
class WorkspaceSidebarControls {
    constructor() {
        this.activePicker = null;
    }

    /**
     * Inject sort controls into the sidebar header.
     * Creates a small toolbar with:
     *   - Sort-by dropdown (created / color / name)
     *   - Asc/Desc toggle button
     */
    _injectSortControls() {
        const sidebarHeader = document.querySelector('.sidebar-header');
        if (!sidebarHeader) {
            logError('[ConversationManager] sidebar-header not found');
            return;
        }

        const sortBar = document.createElement('div');
        sortBar.className = 'conversation-sort-bar';
        sortBar.innerHTML = `
            <select class="sort-select" id="convSortBy" title="Sort workspaces by">
                <option value="created">📅 Creation Time</option>
                <option value="accessed">🕒 Access Time</option>
                <option value="color">🎨 Color</option>
                <option value="name">🔤 Name</option>
            </select>
            <button class="sort-order-btn" id="convSortOrder" title="Toggle ascending/descending">
                ↓ Desc
            </button>
        `;

        sidebarHeader.appendChild(sortBar);

        // Set initial values
        const sortBy = document.getElementById('convSortBy');
        const sortOrder = document.getElementById('convSortOrder');
        if (sortBy) sortBy.value = this.sortConfig.by;
        if (sortOrder) this._updateOrderButton(this.sortConfig.order);
    }

    /**
     * Bind sort control change events.
     */
    _bindSortEvents() {
        const sortBy = document.getElementById('convSortBy');
        const sortOrder = document.getElementById('convSortOrder');

        if (sortBy) {
            sortBy.addEventListener('change', () => {
                this.sortConfig.by = sortBy.value;
                this._reloadConversations();
            });
        }

        if (sortOrder) {
            sortOrder.addEventListener('click', () => {
                this.sortConfig.order = this.sortConfig.order === 'desc' ? 'asc' : 'desc';
                this._updateOrderButton(this.sortConfig.order);
                this._reloadConversations();
            });
        }
    }

    /**
     * Update the sort order button text/icon.
     * @param {'asc'|'desc'} order
     */
    _updateOrderButton(order) {
        const btn = document.getElementById('convSortOrder');
        if (!btn) return;
        if (order === 'asc') {
            btn.textContent = '↑ Asc';
        } else {
            btn.textContent = '↓ Desc';
        }
    }

    // ===== LOADING & RENDERING =====

    _reloadConversations() {
        return loadConversations();
    }

    /**
     * Show the color picker popup for a conversation item.
     * Opens from the workspace color dot: a 3-row x 6-column grid (top row = each hue
     * mixed 50% toward black, middle = the pure hue, bottom = 50% toward white; columns
     * blue, purple, red, orange, yellow, green) plus a side column to clear the color
     * or set the text to white.
     *
     * @param {MouseEvent} event
     * @param {string} convId
     * @param {HTMLElement} itemEl
     */
    showColorPicker(event, convId, itemEl) {
        event.preventDefault();
        event.stopPropagation();

        this._closeMenu();
        this._closeColorPicker();

        const currentColor = itemEl.getAttribute('data-conv-color') || '';

        const picker = document.createElement('div');
        picker.className = 'color-picker-popup';

        // 18 swatches (6 hues x 3 lightness steps) in a 6-column grid.
        const grid = document.createElement('div');
        grid.className = 'color-picker-grid';
        for (const color of WorkspaceSidebarControls.COLORS) {
            // White sits in the side column; legacy colors are no longer offered.
            if (color.name === 'white' || color.legacy) continue;
            const swatch = document.createElement('button');
            swatch.className = `color-swatch ${currentColor === color.name ? 'selected' : ''}`;
            swatch.style.background = color.hex;
            swatch.title = color.label;
            if (currentColor === color.name) {
                swatch.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="3"><polyline points="20 6 9 17 4 12"></polyline></svg>`;
            }
            swatch.addEventListener('click', () => {
                this._setConversationColor(convId, color.name);
                this._closeColorPicker();
            });
            grid.appendChild(swatch);
        }
        picker.appendChild(grid);

        // Side column beside the grid: remove the color, or set it to white.
        const actions = document.createElement('div');
        actions.className = 'color-picker-actions';

        const noColorBtn = document.createElement('button');
        noColorBtn.className = `color-swatch ${currentColor === '' ? 'selected' : ''}`;
        noColorBtn.style.background = 'var(--bg-tertiary)';
        noColorBtn.style.border = '1px solid var(--border)';
        noColorBtn.title = 'No Color';
        noColorBtn.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="var(--text-muted)" stroke-width="3"><line x1="6" y1="6" x2="18" y2="18"></line></svg>`;
        noColorBtn.addEventListener('click', () => {
            this._setConversationColor(convId, null);
            this._closeColorPicker();
        });
        actions.appendChild(noColorBtn);

        const whiteColor = WorkspaceSidebarControls.COLORS.find(c => c.name === 'white');
        const whiteBtn = document.createElement('button');
        whiteBtn.className = `color-swatch ${currentColor === 'white' ? 'selected' : ''}`;
        whiteBtn.style.background = whiteColor.hex;
        whiteBtn.title = 'White';
        if (currentColor === 'white') {
            whiteBtn.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#333" stroke-width="3"><polyline points="20 6 9 17 4 12"></polyline></svg>`;
        }
        whiteBtn.addEventListener('click', () => {
            this._setConversationColor(convId, 'white');
            this._closeColorPicker();
        });
        actions.appendChild(whiteBtn);

        picker.appendChild(actions);

        // Position near the item
        const rect = itemEl.getBoundingClientRect();
        picker.style.position = 'fixed';
        picker.style.left = `${rect.right + 4}px`;
        picker.style.top = `${rect.top}px`;
        picker.style.zIndex = '9999';

        document.body.appendChild(picker);
        this.activePicker = picker;
    }

    /**
     * Close the active color picker popup.
     */
    _closeColorPicker() {
        if (this.activePicker) {
            this.activePicker.remove();
            this.activePicker = null;
        }
    }

    /**
     * Set a conversation's color via API.
     * @param {string} convId
     * @param {string|null} colorName
     */
    async _setConversationColor(convId, colorName) {
        try {
            const response = await fetch(`/api/conversations/${convId}/update`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ color: colorName }),
            });
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            // Reload to refresh list
            this._reloadConversations();
        } catch (e) {
            logError('[ConversationManager] Failed to set color:', e);
            showNotification('Failed to set color', 'error');
        }
    }

    /**
     * Start inline rename for a conversation item.
     * Double-click triggers an input field overlay.
     *
     * @param {string} convId
     * @param {HTMLElement} itemEl
     */
    startRename(convId, itemEl) {
        const titleSpan = itemEl.querySelector('.chat-title');
        if (!titleSpan) return;

        const currentTitle = titleSpan.textContent;
        const input = document.createElement('input');
        input.type = 'text';
        input.value = currentTitle;
        input.className = 'chat-rename-input';
        input.style.cssText = `
            flex: 1; overflow: hidden; background: var(--bg-tertiary);
            border: 1px solid var(--accent); border-radius: 4px;
            color: var(--text-primary); font-size: 14px; padding: 2px 4px;
            outline: none; width: 120px;
        `;

        titleSpan.replaceWith(input);
        input.focus();
        input.select();

        const finishRename = async () => {
            const newTitle = input.value.trim() || 'New Workspace';
            if (newTitle !== currentTitle) {
                try {
                    const response = await fetch(`/api/conversations/${convId}/update`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ title: newTitle }),
                    });
                    if (!response.ok) throw new Error(`HTTP ${response.status}`);
                } catch (e) {
                    logError('[ConversationManager] Failed to rename:', e);
                    showNotification('Failed to rename workspace', 'error');
                }
            }
            this._reloadConversations();
        };

        input.addEventListener('blur', finishRename);
        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') input.blur();
            if (e.key === 'Escape') {
                input.value = currentTitle;
                input.blur();
            }
        });
    }

    // ===== HELPERS =====

    /**
     * Get color info object by name.
     * @param {string|null} colorName
     * @returns {{name: string, hex: string, label: string}|null}
     */
    _getColorInfo(colorName) {
        if (!colorName) return null;
        return WorkspaceSidebarControls.COLORS.find(c => c.name === colorName) || null;
    }
}

// Workspace text palette: 6 hues x 3 lightness steps, plus white (offered as its own
// button beside the grid). Mirrors app/workspace_colors.py on the server - keep both in
// sync. Rendered row by row in a 6-column grid: top row = hue at 50% toward black,
// middle row = the pure hue, bottom row = hue at 50% toward white; columns run
// blue, purple, red, orange, yellow, green. Each entry has:
//   - name:   key used in DB and API
//   - hex:    hex color for rendering
//   - label:  human-readable label
WorkspaceSidebarControls.COLORS = [
    { name: "blue_dark",    hex: "#1e417b", label: "Blue (dark)" },
    { name: "purple_dark",  hex: "#542a7c", label: "Purple (dark)" },
    { name: "red_dark",     hex: "#782222", label: "Red (dark)" },
    { name: "orange_dark",  hex: "#7c3a0b", label: "Orange (dark)" },
    { name: "yellow_dark",  hex: "#755a04", label: "Yellow (dark)" },
    { name: "green_dark",   hex: "#11622f", label: "Green (dark)" },
    { name: "blue",         hex: "#3b82f6", label: "Blue" },
    { name: "purple",       hex: "#a855f7", label: "Purple" },
    { name: "red",          hex: "#ef4444", label: "Red" },
    { name: "orange",       hex: "#f97316", label: "Orange" },
    { name: "yellow",       hex: "#eab308", label: "Yellow" },
    { name: "green",        hex: "#22c55e", label: "Green" },
    { name: "blue_light",   hex: "#9dc0fa", label: "Blue (light)" },
    { name: "purple_light", hex: "#d4aafb", label: "Purple (light)" },
    { name: "red_light",    hex: "#f7a2a2", label: "Red (light)" },
    { name: "orange_light", hex: "#fcb98a", label: "Orange (light)" },
    { name: "yellow_light", hex: "#f4d984", label: "Yellow (light)" },
    { name: "green_light",  hex: "#90e2ae", label: "Green (light)" },
    { name: "white",        hex: "#ffffff", label: "White" },
    // Colors an older version of the picker offered. Not shown in the grid anymore, but
    // kept so an existing workspace keeps its title color (the picker skips them).
    { name: "pink",         hex: "#ec4899", label: "Pink (legacy)", legacy: true },
    { name: "gray",         hex: "#6b7280", label: "Gray (legacy)", legacy: true }
];

