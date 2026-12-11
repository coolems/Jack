/**
 * preview/preview-image-interact.js - mouse interaction on the image viewer
 *
 * Wheel = zoom to cursor, middle-button hold + drag = pan, left drag = the active
 * tool gesture: crop zone / copy zone / pencil strokes. Selection is drawn as a
 * dashed overlay div (#imgSelection) so the image canvas itself is never touched.
 */
import { PreviewManager } from './preview-class.js';

Object.assign(PreviewManager.prototype, {
    /** Bind wheel/mouse handlers on the viewer. Called once per image setup. */
    _imgBindInteractions() {
        const t = this._img;
        if (!t || t._bound) return;
        t._bound = true;

        const viewer = t.viewer;

        // --- Wheel zoom (to the cursor position) ---
        viewer.addEventListener('wheel', (e) => {
            if (!t.original) return;
            e.preventDefault();
            const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
            const rect = viewer.getBoundingClientRect();
            const mx = e.clientX - rect.left, my = e.clientY - rect.top;
            this._imgSetZoom(t.zoom * factor, mx, my);
        }, { passive: false });

        // --- Mouse: pan (button 1), tool gesture (button 0) ---
        viewer.addEventListener('mousedown', (e) => this._imgMouseDown(e));
        // Window-level move/up listeners bind ONCE per manager: each handler reads
        // this._img, so rebinding them per image would stack duplicates (one drag
        // firing N strokes after N images opened).
        if (!this._imgWindowBound) {
            this._imgWindowBound = true;
            window.addEventListener('mousemove', (e) => this._imgMouseMove(e));
            window.addEventListener('mouseup', (e) => this._imgMouseUp(e));
        }
    },

    /**
     * Apply a zoom level, optionally keeping the viewer point (mx,my) fixed.
     * The canvas is scaled with CSS width/height; centering is done by margins
     * through the scroll container, so clamp the size and let overflow scroll.
     */
    _imgSetZoom(zoom, mx, my) {
        const t = this._img;
        if (!t) return;
        const z = Math.min(20, Math.max(0.02, zoom));
        const viewer = t.viewer;

        if (mx === undefined) {
            // No anchor point: just resize and center via scroll.
            t.zoom = z;
            t.canvas.style.width = (t.model.width * z) + 'px';
            t.canvas.style.height = (t.model.height * z) + 'px';
            viewer.scrollLeft = (viewer.scrollWidth - viewer.clientWidth) / 2;
            viewer.scrollTop = (viewer.scrollHeight - viewer.clientHeight) / 2;
            return;
        }

        // Anchor zoom at the cursor: keep the image point under (mx,my) fixed.
        t.fitMode = false;          // explicit user zoom - stop auto-refitting on resize
        const oldZ = t.zoom;
        const px = (viewer.scrollLeft + mx) / oldZ;
        const py = (viewer.scrollTop + my) / oldZ;
        t.zoom = z;
        t.canvas.style.width = (t.model.width * z) + 'px';
        t.canvas.style.height = (t.model.height * z) + 'px';
        viewer.scrollLeft = px * z - mx;
        viewer.scrollTop = py * z - my;
    },

    /** Map a viewer client point to native image pixels (clamped to bounds). */
    _imgImagePoint(e) {
        const t = this._img;
        const rect = t.canvas.getBoundingClientRect();
        const x = Math.round((e.clientX - rect.left) / t.zoom);
        const y = Math.round((e.clientY - rect.top) / t.zoom);
        return {
            x: Math.max(0, Math.min(t.model.width, x)),
            y: Math.max(0, Math.min(t.model.height, y))
        };
    },

    _imgMouseDown(e) {
        const t = this._img;
        if (!t || !t.original || !t.viewer.contains(e.target)) return;

        if (e.button === 1) {
            // Middle mouse: hold + drag pans the viewer.
            e.preventDefault();
            t._pan = { x: e.clientX, y: e.clientY, sl: t.viewer.scrollLeft, st: t.viewer.scrollTop };
            t.viewer.classList.add('img-panning');
            return;
        }
        if (e.button !== 0 || !t.tool) return;   // left button only, only with a tool
        e.preventDefault();

        const p = this._imgImagePoint(e);
        if (t.tool === 'draw') {
            t._drawing = true;
            t._last = p;
            this._imgDrawSegment(p, p);
        } else {
            t._selecting = { x0: p.x, y0: p.y };
            this._imgShowSelection(p.x, p.y, 0, 0);
        }
    },

    _imgMouseMove(e) {
        const t = this._img;
        if (!t) return;

        if (t._pan) {
            t.viewer.scrollLeft = t._pan.sl - (e.clientX - t._pan.x);
            t.viewer.scrollTop = t._pan.st - (e.clientY - t._pan.y);
            return;
        }
        if (t._drawing) {
            const p = this._imgImagePoint(e);
            this._imgDrawSegment(t._last, p);
            t._last = p;
            return;
        }
        if (t._selecting) {
            const p = this._imgImagePoint(e);
            const s = t._selecting;
            this._imgShowSelection(Math.min(s.x0, p.x), Math.min(s.y0, p.y),
                Math.abs(p.x - s.x0), Math.abs(p.y - s.y0));
        }
    },

    _imgMouseUp(e) {
        const t = this._img;
        if (!t) return;

        if (t._pan && e.button === 1) {
            t._pan = null;
            t.viewer.classList.remove('img-panning');
            return;
        }
        if (e.button !== 0) return;

        if (t._drawing) {
            t._drawing = false;
            t._last = null;
            t.dirty = true;
            this._imgUpdateBadge();
            return;
        }
        if (t._selecting) {
            const p = this._imgImagePoint(e);
            const s = t._selecting;
            t._selecting = null;
            const x = Math.min(s.x0, p.x), y = Math.min(s.y0, p.y);
            const w = Math.abs(p.x - s.x0), h = Math.abs(p.y - s.y0);
            this._imgHideSelection();
            if (w < 3 || h < 3) return;   // a click, not a zone
            if (t.tool === 'crop') {
                this.cropTo(x, y, w, h);
                this._imgSetTool('crop');   // toggle off after applying
            } else if (t.tool === 'copy') {
                this.regionBlob(x, y, w, h).then(blob => {
                    if (!blob) return;
                    if (navigator.clipboard && window.ClipboardItem) {
                        navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })])
                            .then(() => this.showNotification('Region copied to clipboard', 'success'))
                            .catch(err => this.showNotification('Clipboard copy failed: ' + err.message, 'error'));
                    } else {
                        this.showNotification('Clipboard image API not available in this browser', 'warning');
                    }
                });
                this._imgSetTool('copy');   // toggle off after applying
            }
        }
    },

    /** Draw one pencil segment (native image pixels) onto the model + blit it. */
    _imgDrawSegment(from, to) {
        const t = this._img;
        const mctx = t.model.getContext('2d');
        // Strokes are specified in native model pixels - drop any transform so a rotate
        // or flip can never bend the pencil away from the cursor.
        mctx.setTransform(1, 0, 0, 1, 0, 0);
        // Pen size is a SCREEN size: divide by zoom so a 4px pen looks 4px at any zoom
        // (at fit-zoom on a large photo a native 4px stroke is under one screen pixel).
        const lw = Math.max(1, t.penSize / (t.zoom || 1));
        mctx.strokeStyle = t.color;
        mctx.lineWidth = lw;
        mctx.lineCap = 'round';
        mctx.lineJoin = 'round';
        mctx.beginPath();
        mctx.moveTo(from.x, from.y);
        mctx.lineTo(to.x, to.y);
        mctx.stroke();
        // Blit only the touched strip for smooth strokes on big images.
        const pad = lw + 2;
        const x = Math.max(0, Math.min(from.x, to.x) - pad);
        const y = Math.max(0, Math.min(from.y, to.y) - pad);
        const w = Math.min(t.model.width - x, Math.abs(from.x - to.x) + 2 * pad);
        const h = Math.min(t.model.height - y, Math.abs(from.y - to.y) + 2 * pad);
        t.ctx.clearRect(x, y, w, h);
        t.ctx.drawImage(t.model, x, y, w, h, x, y, w, h);
    },

    // --- Selection overlay (stage coordinates - scrolls with the image) ---
    _imgShowSelection(nx, ny, nw, nh) {
        const t = this._img;
        const stage = t.viewer.querySelector('.img-stage');
        if (!stage) return;
        let box = document.getElementById('imgSelection');
        if (!box) {
            box = document.createElement('div');
            box.id = 'imgSelection';
            box.className = 'img-selection';
            stage.appendChild(box);
        }
        box.style.display = 'block';
        box.style.left = (nx * t.zoom) + 'px';
        box.style.top = (ny * t.zoom) + 'px';
        box.style.width = (nw * t.zoom) + 'px';
        box.style.height = (nh * t.zoom) + 'px';
    },

    _imgHideSelection() {
        const box = document.getElementById('imgSelection');
        if (box) box.style.display = 'none';
    }
});
