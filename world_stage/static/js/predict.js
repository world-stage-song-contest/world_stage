(function () {
    const list = document.getElementById('sortable-list');
    const submit = document.getElementById('predict-submit');
    let area = document.getElementById('inactive-area');
    const total = list.querySelectorAll('.predictions-item').length;

    const POS_CLASSES = ['pred-first', 'pred-second', 'pred-third',
                         'pred-direct-to-final', 'pred-second-chance', 'pred-last'];
    const dtf = parseInt(list.dataset.dtf || '0', 10);
    const sc = parseInt(list.dataset.sc || '0', 10);
    const isFinal = (dtf + sc) <= 0;

    function classForPosition(pos) {
        if (pos === 1) return 'pred-first';
        if (pos === 2) return 'pred-second';
        if (pos === 3) return 'pred-third';
        if (pos === total) return 'pred-last';
        if (!isFinal) {
            if (pos <= dtf) return 'pred-direct-to-final';
            if (pos <= dtf + sc) return 'pred-second-chance';
        }
        return null;
    }

    function setPosition(item, pos) {
        const input = item.querySelector('.position-input');
        item.querySelector('.position-label').textContent = pos || '—';
        input.value = pos || '';
        input.disabled = !pos;
        POS_CLASSES.forEach(function (c) { item.classList.remove(c); });
        const cls = pos && classForPosition(pos);
        if (cls) item.classList.add(cls);
    }

    function slots() {
        return Array.from(list.children).filter(function (child) {
            return child === area || child.classList.contains('predictions-item');
        });
    }

    // Cards above the inactive area count from 1st, cards below it count back from last.
    function updatePositions() {
        if (area && !area.querySelector('.predictions-item')) {
            area.remove();
            area = null;
        }
        const children = slots();
        const areaIndex = children.indexOf(area);
        let pos = 1;
        children.forEach(function (child, index) {
            if (child === area) {
                pos = total - (children.length - index - 1) + 1;
                area.querySelectorAll('.predictions-item').forEach(function (item) {
                    setPosition(item, null);
                });
                return;
            }
            setPosition(child, pos++);
        });
        submit.disabled = areaIndex >= 0;
    }

    // Cards leave the inactive area only when dragged fully outside it, and never go back in.
    function placeAt(item, y) {
        if (area) {
            const rect = area.getBoundingClientRect();
            if (y >= rect.top && y <= rect.bottom) return;
        }
        const children = slots().filter(function (child) { return child !== item; });
        let next = null;
        for (const child of children) {
            const rect = child.getBoundingClientRect();
            if (y < rect.top + rect.height / 2) {
                next = child;
                break;
            }
        }
        if (item.parentNode === list && item.nextElementSibling === next) return;
        list.insertBefore(item, next);
        updatePositions();
    }

    let dragSrc = null;

    list.addEventListener('dragstart', function (e) {
        dragSrc = e.target.closest('.predictions-item');
        if (!dragSrc) return;
        dragSrc.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', '');
    });

    document.addEventListener('dragover', function (e) {
        if (!dragSrc) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        placeAt(dragSrc, e.clientY);
    });

    document.addEventListener('drop', function (e) {
        if (dragSrc) e.preventDefault();
    });

    list.addEventListener('dragend', function () {
        if (dragSrc) dragSrc.classList.remove('dragging');
        dragSrc = null;
        updatePositions();
    });

    let touchItem = null;
    let touchClone = null;
    let touchOffsetY = 0;
    let touchY = 0;

    function autoScroll() {
        if (!touchItem) return;
        const edge = 60;
        let dy = 0;
        if (touchY < edge) dy = -(edge - touchY) / 4;
        else if (touchY > window.innerHeight - edge) dy = (touchY - window.innerHeight + edge) / 4;
        if (dy) {
            window.scrollBy(0, dy);
            placeAt(touchItem, touchY);
        }
        requestAnimationFrame(autoScroll);
    }

    list.addEventListener('touchstart', function (e) {
        // Only the drag handle starts a drag, so the rest of the card can scroll the page.
        if (!e.target.closest('.drag-handle')) return;
        touchItem = e.target.closest('.predictions-item');
        if (!touchItem) return;
        const touch = e.touches[0];
        const rect = touchItem.getBoundingClientRect();
        touchOffsetY = touch.clientY - rect.top;
        touchY = touch.clientY;

        touchClone = touchItem.cloneNode(true);
        touchClone.classList.add('touch-clone');
        touchClone.style.width = rect.width + 'px';
        touchClone.style.left = rect.left + 'px';
        touchClone.style.top = touch.clientY - touchOffsetY + 'px';
        document.body.appendChild(touchClone);
        touchItem.classList.add('dragging');
        requestAnimationFrame(autoScroll);
    }, { passive: true });

    list.addEventListener('touchmove', function (e) {
        if (!touchItem || !touchClone) return;
        e.preventDefault();
        touchY = e.touches[0].clientY;
        touchClone.style.top = touchY - touchOffsetY + 'px';
        placeAt(touchItem, touchY);
    }, { passive: false });

    function endTouch() {
        if (touchItem) touchItem.classList.remove('dragging');
        if (touchClone) touchClone.remove();
        touchItem = null;
        touchClone = null;
        updatePositions();
    }

    list.addEventListener('touchend', endTouch, { passive: true });
    list.addEventListener('touchcancel', endTouch, { passive: true });

    updatePositions();
}());
