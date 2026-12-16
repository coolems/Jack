/*
     * files-panel.js - split from file-handler.js on 2026-09-18 (verbatim cut/paste).
     * Part of the CLIENT/static/ui/files/ module group. Load order matters:
     * files-state.js must load first; see index.html script tags.
     */

    
// Files panel toggle + panel resize drag logic.

// ===== ACTIONS GROUP RELOCATION =====
// The settings icon, the Files toggle and the working-root field live beside the prompt frame
// (.input-side-bar, index.html). While the Files panel is open they are moved into the top of
// the panel (#filesPanelTools) so the file tree owns every pixel below them; closing the panel
// puts the same node back into the prompt frame's slot.

function _getHeaderActions() { return document.getElementById('headerActions'); }
function _getFilesPanelTools() { return document.getElementById('filesPanelTools'); }
function _getInputSideBar() { return document.getElementById('inputSideBar'); }

function relocateHeaderActionsIntoPanel() {
    const actions = _getHeaderActions();
    const tools = _getFilesPanelTools();
    if (!actions || !tools) return;
    actions.classList.remove('in-training-panel', 'in-downloads-panel', 'in-settings-panel', 'in-console-panel');
    actions.classList.add('in-files-panel');
    tools.appendChild(actions);
    const slot = _getInputSideBar();
    // Flagged, not :empty - the slot's markup indentation is a text node, so :empty never matches.
    if (slot) slot.classList.add('is-empty');
}

function relocateHeaderActionsToInputArea() {
    const actions = _getHeaderActions();
    const slot = _getInputSideBar();
    if (!actions || !slot) return;
    actions.classList.remove('in-files-panel');
    // Insert BEFORE #consoleMini: the console dock is the slot's other child and must stay
    // below the icons (appendChild would put the icons under the console).
    slot.insertBefore(actions, document.getElementById('consoleMini'));
    slot.classList.remove('is-empty');
}

// ===== PANEL TOGGLE =====
function toggleFilesPanel() {

    const panel = document.getElementById('filesPanel');

    const btn = document.getElementById('filesToggleBtn');

    COOLEMS.filesPanelOpen = !COOLEMS.filesPanelOpen;

    panel.classList.toggle('collapsed', !COOLEMS.filesPanelOpen);

    btn.classList.toggle('active', COOLEMS.filesPanelOpen);

    // Clear inline width when collapsing so CSS .collapsed { width: 0 } takes effect

    if (!COOLEMS.filesPanelOpen) {

        panel.style.width = '';

        relocateHeaderActionsToInputArea();

    } else {

        relocateHeaderActionsIntoPanel();

    }

    if (COOLEMS.filesPanelOpen) loadTree();

    if (window.innerWidth <= 768) panel.classList.toggle('open', COOLEMS.filesPanelOpen);

}

// ===== PANEL RESIZE DRAG LOGIC =====



(function initPanelResize() {

    const MIN_WIDTH = 150;

    const MAX_WIDTH_RATIO = 0.7; // max 70% of viewport



    // --- Preview Panel Resize ---

    const previewPanel = document.getElementById('previewPanel');

    const previewHandle = document.getElementById('previewResizeHandle');



    if (previewPanel && previewHandle) {

        let isResizingPreview = false;

        let startX = 0;

        let startWidth = 0;



        previewHandle.addEventListener('mousedown', function(e) {

            e.preventDefault();

            e.stopPropagation();

            isResizingPreview = true;

            startX = e.clientX;

            startWidth = previewPanel.offsetWidth;

            previewHandle.classList.add('active');

            document.body.classList.add('resizing-panel');

        });



        document.addEventListener('mousemove', function(e) {

            if (!isResizingPreview) return;

            const delta = startX - e.clientX;

            const newWidth = Math.max(MIN_WIDTH, Math.min(startWidth + delta, window.innerWidth * MAX_WIDTH_RATIO));

            previewPanel.style.width = newWidth + 'px';

            localStorage.setItem('previewPanelWidth', String(newWidth));

        });



        document.addEventListener('mouseup', function() {

            if (!isResizingPreview) return;

            isResizingPreview = false;

            previewHandle.classList.remove('active');

            document.body.classList.remove('resizing-panel');

        });

    }



    // --- Files Panel Resize ---

    const filesPanel = document.getElementById('filesPanel');

    const filesHandle = document.getElementById('filesResizeHandle');



    if (filesPanel && filesHandle) {

        let isResizingFiles = false;

        let startX = 0;

        let startWidth = 0;



        filesHandle.addEventListener('mousedown', function(e) {

            e.preventDefault();

            e.stopPropagation();

            isResizingFiles = true;

            startX = e.clientX;

            startWidth = filesPanel.offsetWidth;

            filesHandle.classList.add('active');

            document.body.classList.add('resizing-panel');

        });



        document.addEventListener('mousemove', function(e) {

            if (!isResizingFiles) return;

            const delta = startX - e.clientX;

            const newWidth = Math.max(MIN_WIDTH, Math.min(startWidth + delta, window.innerWidth * MAX_WIDTH_RATIO));

            filesPanel.style.width = newWidth + 'px';

            localStorage.setItem('filesPanelWidth', String(newWidth));

        });



        document.addEventListener('mouseup', function() {

            if (!isResizingFiles) return;

            isResizingFiles = false;

            filesHandle.classList.remove('active');

            document.body.classList.remove('resizing-panel');

        });

    }



    // --- Restore saved widths on load ---

    function restorePanelWidths() {

        const savedPreview = localStorage.getItem('previewPanelWidth');

        if (savedPreview && previewPanel && !previewPanel.classList.contains('collapsed')) {

            previewPanel.style.width = savedPreview + 'px';

        }



        const savedFiles = localStorage.getItem('filesPanelWidth');

        if (savedFiles && filesPanel && !filesPanel.classList.contains('collapsed')) {

            filesPanel.style.width = savedFiles + 'px';

        }

    }



    setTimeout(restorePanelWidths, 100);



    // Also restore when panels are opened (after toggle)

    const origToggleFiles = window.toggleFilesPanel;

    if (origToggleFiles) {

        window.toggleFilesPanel = function() {

            origToggleFiles();

            setTimeout(function() {

                const savedFiles = localStorage.getItem('filesPanelWidth');

                if (savedFiles && filesPanel && !filesPanel.classList.contains('collapsed')) {

                    filesPanel.style.width = savedFiles + 'px';

                }

            }, 350);

        };

    }



    // Restore preview width when a file is previewed

    const origPreviewFile = window.previewFile;

    if (origPreviewFile) {

        window.previewFile = function(path) {

            origPreviewFile(path);

            setTimeout(function() {

                const savedPreview = localStorage.getItem('previewPanelWidth');

                if (savedPreview && previewPanel && !previewPanel.classList.contains('collapsed')) {

                    previewPanel.style.width = savedPreview + 'px';

                }

            }, 350);

        };

    }

})();
