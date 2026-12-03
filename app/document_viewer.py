"""Native-resolution, client-side review of a stored PNG page."""
import streamlit as st


_show_page = st.components.v2.component(
    "visor_de_guia",
    html="""
    <section class="viewer" aria-label="Visor de guía">
        <div class="tools" role="group" aria-label="Controles del visor">
            <button type="button" data-action="out" aria-label="Alejar" title="Alejar">−</button>
            <output aria-label="Zoom" aria-live="polite">100 %</output>
            <button type="button" data-action="in" aria-label="Acercar" title="Acercar">+</button>
            <button type="button" data-action="fit" title="Ajustar la página a la vista">Ajustar</button>
            <button type="button" data-action="full" title="Pantalla completa" hidden>Pantalla completa</button>
        </div>
        <div class="viewport" tabindex="0" role="region" aria-label="Página de la guía desplazable">
            <div class="sheet"><img alt="Página escaneada de la guía" draggable="false"></div>
        </div>
        <p class="unavailable" role="status" hidden>No se pudo mostrar la imagen de esta página.</p>
    </section>
    """,
    css="""
    .viewer { overflow: hidden; border: 1px solid var(--st-border-color, #d4dcdf);
              border-radius: .5rem; background: var(--st-background-color, white); }
    .viewer[hidden], [hidden] { display: none; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: .3rem;
             padding: .4rem; background: var(--st-background-color, white); }
    .tools button { font: inherit; font-size: .85rem; line-height: 1.25; min-height: 2rem;
                    min-width: 2rem; padding: .25rem .5rem; border-radius: .35rem;
                    cursor: pointer; color: inherit; background: transparent;
                    border: 1px solid var(--st-border-color, #d4dcdf); }
    .tools button:hover:not(:disabled) { background: var(--st-secondary-background-color, #edf3f2); }
    .tools button:disabled { opacity: .45; cursor: default; }
    .tools output { min-width: 3.5rem; text-align: center; font-size: .85rem;
                    font-variant-numeric: tabular-nums; }
    .viewport { overflow: auto; height: clamp(230px, 64vh, 740px); scrollbar-gutter: stable;
                background: var(--st-secondary-background-color, #edf3f2); }
    .viewport:focus-visible, button:focus-visible { outline: 2px solid var(--st-primary-color, #d6421f);
                                                   outline-offset: -2px; }
    .sheet { width: max-content; height: max-content; min-width: 100%; min-height: 100%;
             display: grid; place-items: center; }
    .sheet img { display: block; max-width: none; max-height: none; user-select: none; }
    .movable img { cursor: grab; }
    .dragging img { cursor: grabbing; }
    .unavailable { margin: .5rem; }
    .viewer:is(:fullscreen, :popover-open) {
        display: flex; flex-direction: column; border: 0; border-radius: 0;
    }
    .viewer:popover-open { position: fixed; inset: 0; width: 100vw; height: 100dvh; margin: 0; padding: 0; }
    .viewer:is(:fullscreen, :popover-open) .viewport { height: auto; min-height: 0; flex: 1; }
    """,
    js="""
    export default function ({ parentElement, data }) {
        if (!data || !data.byteLength) return;
        const panel = parentElement.querySelector(".viewer");
        const viewport = panel.querySelector(".viewport");
        const image = viewport.querySelector("img");
        const percent = panel.querySelector("output");
        const zoomOut = panel.querySelector('[data-action="out"]');
        const zoomIn = panel.querySelector('[data-action="in"]');
        const fit = panel.querySelector('[data-action="fit"]');
        const full = panel.querySelector('[data-action="full"]');
        const unavailable = panel.querySelector(".unavailable");
        const minimum = 50, maximum = 300, step = 25;
        let zoom = Number(percent.dataset.zoom || 100);
        let drag;
        const source = URL.createObjectURL(new Blob([data], { type: "image/png" }));
        const controller = new AbortController();
        const options = { signal: controller.signal };
        const clamp = (value, low, high) => Math.max(low, Math.min(value, high));

        const center = () => {
            const rect = viewport.getBoundingClientRect();
            return { x: rect.left + viewport.clientWidth / 2, y: rect.top + viewport.clientHeight / 2 };
        };

        function layout(nextZoom, at) {
            zoom = clamp(nextZoom, minimum, maximum);
            percent.dataset.zoom = zoom;
            percent.textContent = zoom + " %";
            zoomOut.disabled = zoom <= minimum;
            zoomIn.disabled = zoom >= maximum;
            if (!image.naturalWidth || !viewport.clientWidth || !viewport.clientHeight) return;
            const previous = image.getBoundingClientRect();
            const keepPoint = at && previous.width && previous.height;
            const x = keepPoint ? clamp((at.x - previous.left) / previous.width, 0, 1) : 0;
            const y = keepPoint ? clamp((at.y - previous.top) / previous.height, 0, 1) : 0;
            const scale = Math.min(1, viewport.clientWidth / image.naturalWidth,
                                      viewport.clientHeight / image.naturalHeight) * zoom / 100;
            image.style.width = Math.max(1, Math.floor(image.naturalWidth * scale)) + "px";
            image.style.height = "auto";
            if (keepPoint) {
                const current = image.getBoundingClientRect();
                viewport.scrollLeft += current.left + x * current.width - at.x;
                viewport.scrollTop += current.top + y * current.height - at.y;
            }
            viewport.classList.toggle("movable", viewport.scrollWidth > viewport.clientWidth ||
                                                 viewport.scrollHeight > viewport.clientHeight);
        }

        image.addEventListener("load", () => { unavailable.hidden = true; layout(zoom); }, options);
        image.addEventListener("error", () => { unavailable.hidden = false; }, options);
        image.src = source;
        const resize = new ResizeObserver(() => layout(zoom));
        resize.observe(viewport);
        zoomOut.addEventListener("click", () => layout(zoom - step, center()), options);
        zoomIn.addEventListener("click", () => layout(zoom + step, center()), options);
        fit.addEventListener("click", () => {
            layout(100);
            viewport.scrollTo(0, 0);
        }, options);
        viewport.addEventListener("wheel", event => {
            if (!event.ctrlKey || !event.deltaY) return;
            event.preventDefault();
            layout(zoom + (event.deltaY < 0 ? step : -step), { x: event.clientX, y: event.clientY });
        }, { ...options, passive: false });

        viewport.addEventListener("pointerdown", event => {
            if (event.pointerType !== "mouse" || event.button !== 0 || event.target !== image ||
                !viewport.classList.contains("movable")) return;
            viewport.focus({ preventScroll: true });
            viewport.setPointerCapture(event.pointerId);
            drag = { id: event.pointerId, x: event.clientX, y: event.clientY,
                     left: viewport.scrollLeft, top: viewport.scrollTop };
            viewport.classList.add("dragging");
            event.preventDefault();
        }, options);
        viewport.addEventListener("pointermove", event => {
            if (drag?.id !== event.pointerId) return;
            viewport.scrollTo(drag.left + drag.x - event.clientX, drag.top + drag.y - event.clientY);
        }, options);
        viewport.addEventListener("lostpointercapture", () => {
            drag = undefined;
            viewport.classList.remove("dragging");
        }, options);

        const isFull = () => (panel.getRootNode().fullscreenElement || document.fullscreenElement) === panel;
        const supportsOverlay = typeof panel.showPopover === "function";
        const isOverlay = () => supportsOverlay && panel.matches(":popover-open");
        const updateFullscreen = () => {
            full.textContent = isFull() || isOverlay() ? "Salir de pantalla completa" : "Pantalla completa";
        };
        const closeOverlay = () => {
            if (isOverlay()) panel.hidePopover();
            panel.removeAttribute("popover");
            updateFullscreen();
        };
        full.hidden = !(supportsOverlay || (document.fullscreenEnabled && panel.requestFullscreen));
        full.addEventListener("click", async () => {
            if (isOverlay()) {
                closeOverlay();
                return;
            }
            if (isFull()) {
                await document.exitFullscreen();
                return;
            }
            if (document.fullscreenEnabled && panel.requestFullscreen) {
                try {
                    await panel.requestFullscreen();
                    return;
                } catch {
                    // Embedded browsers can permit overlays while denying native fullscreen.
                }
            }
            if (supportsOverlay) {
                panel.setAttribute("popover", "manual");
                panel.showPopover();
                full.focus();
                updateFullscreen();
            }
        }, options);
        document.addEventListener("fullscreenchange", updateFullscreen, options);
        panel.addEventListener("keydown", event => {
            if (event.key === "Escape" && isOverlay()) {
                event.preventDefault();
                closeOverlay();
                full.focus();
            }
        }, options);

        return () => {
            controller.abort();
            closeOverlay();
            resize.disconnect();
            URL.revokeObjectURL(source);
        };
    }
    """,
)

def document_viewer(image, *, key):
    if image:
        _show_page(data=image, key=key, width="stretch")
    else:
        st.caption("Vista previa no disponible.")
