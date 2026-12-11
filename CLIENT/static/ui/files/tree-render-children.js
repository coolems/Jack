/*
     * tree-render-children.js - split from file-handler.js on 2026-09-18 (verbatim cut/paste).
     * Part of the CLIENT/static/ui/files/ module group. Load order matters:
     * files-state.js must load first; see index.html script tags.
     */

    
// Renders nested folder children into HTML.



function renderChildrenItems(items, parentPath) {

    let html = '';

    for (const item of items) {

        const itemPath = parentPath + '/' + item.name;

        const isSelected = selectedItems.has(itemPath);



        if (item.type === 'folder') {

            // 2026-11-30: nested folder rows are draggable too - see tree-render-items.js.
            // Without draggable + ondragstart the browser starts no drag for a folder row.
            html += `<div class="tree-item tree-folder" data-path="${escapeAttr(itemPath)}">`;

            html += `<div class="tree-item-main tree-folder-draggable" draggable="true" `;

            html += `onclick="toggleFolder('${escapeJsAttr(itemPath)}')" `;

            html += `ondragstart="handleFileDragStart(event, '${escapeJsAttr(itemPath)}', '${escapeJsAttr(item.name)}')" `;

            html += `title="Drag to move, click to open">`;

            html += `<span class="tree-arrow">▶</span>`;

            html += `<span class="tree-icon">📁</span>`;

            html += `<span class="tree-name">${escapeHtml(item.name)}</span>`;

            // 2026-12-10: the hover action strip sits between the name and the meta
            // column (was the leading slot of the row). Invisible until hover.
            // stopPropagation keeps button/checkbox clicks from toggling the folder.
            html += `<div class="tree-item-actions" onclick="event.stopPropagation()">`;

            html += `<button class="tree-action-btn" onclick="downloadSingle('${escapeJsAttr(itemPath)}')" title="Download"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path></svg></button>`;

            html += `<button class="tree-action-btn delete" onclick="deleteItem('${escapeJsAttr(itemPath)}')" title="Delete"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg></button>`;

            html += `<input type="checkbox" class="tree-checkbox" ${isSelected ? 'checked' : ''} onchange="toggleSelect('${escapeJsAttr(itemPath)}', this.checked)">`;

            html += `</div>`;

            html += `<span class="tree-meta">folder</span>`;

            html += `<span class="tree-drag-hint" title="Drag to move">⠿</span>`;

            html += `</div></div>`;

        } else {

            const isHtml = item.name.toLowerCase().endsWith('.html') || item.name.toLowerCase().endsWith('.htm');

            html += `<div class="tree-item tree-file" data-path="${escapeAttr(itemPath)}">`;

            html += `<div class="tree-item-main tree-file-draggable" draggable="true" `;

            html += `onclick="previewFile('${escapeJsAttr(itemPath)}')" `;

            html += `ondragstart="handleFileDragStart(event, '${escapeJsAttr(itemPath)}', '${escapeJsAttr(item.name)}')" `;

            html += `title="Drag to prompt or click to preview">`;

            html += `<span class="tree-arrow"></span>`;

            html += `<span class="tree-icon">${getFileIcon(item.name)}</span>`;

            html += `<span class="tree-name">${escapeHtml(item.name)}</span>`;

            // 2026-12-10: the hover action strip sits between the name and the meta
            // column (was the leading slot of the row). Invisible until hover.
            // stopPropagation keeps button/checkbox clicks from previewing the file.
            html += `<div class="tree-item-actions" onclick="event.stopPropagation()">`;

            const isPy = item.name.toLowerCase().endsWith('.py');

            if (isHtml) {

                html += `<button class="tree-action-btn open" onclick="openFileTree('${escapeJsAttr(itemPath)}')" title="Open"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path><polyline points="15 3 21 3 21 9"></polyline><line x1="10" y1="14" x2="21" y2="3"></line></svg></button>`;

            }

            if (isPy) {

                html += `<button class="tree-action-btn run" onclick="runPythonFile('${escapeJsAttr(itemPath)}')" title="Run Python"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg></button>`;

            }

            html += `<button class="tree-action-btn" onclick="downloadSingle('${escapeJsAttr(itemPath)}')" title="Download"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"></path></svg></button>`;

            html += `<button class="tree-action-btn delete" onclick="deleteItem('${escapeJsAttr(itemPath)}')" title="Delete"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"></polyline><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path></svg></button>`;

            html += `<input type="checkbox" class="tree-checkbox" ${isSelected ? 'checked' : ''} onchange="toggleSelect('${escapeJsAttr(itemPath)}', this.checked)">`;

            html += `</div>`;

            html += `<span class="tree-meta">${formatFileSize(item.size)}</span>`;

            html += `<span class="tree-drag-hint" title="Drag to prompt">⠿</span>`;

            html += `</div></div>`;

        }

    }

    return html;

}
