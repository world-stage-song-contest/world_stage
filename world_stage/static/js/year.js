/**
 * @param {HTMLInputElement} cb
 */
function toggleEntryCategory(cb) {
    document.querySelectorAll(`tr[data-entry-category="${cb.value}"]`).forEach(row => {
        row.classList.toggle('collapsed', !cb.checked);
    });
}

document.addEventListener('DOMContentLoaded', () => {
    const filters = document.getElementById('entry-category-filters');
    if (!filters) return;

    const checkboxes = [...filters.querySelectorAll('input[type="checkbox"]')];
    let pressTimer;
    let pressedCheckbox;
    let longPressedCheckbox;
    let startX;
    let startY;

    function checkboxFor(target) {
        const control = target.closest('input, label');
        const checkbox = control instanceof HTMLLabelElement ? control.control : control;
        return checkboxes.includes(checkbox) ? checkbox : null;
    }

    function selectOnly(selected) {
        checkboxes.forEach(checkbox => {
            checkbox.checked = checkbox === selected;
            toggleEntryCategory(checkbox);
        });
    }

    function cancelPress() {
        clearTimeout(pressTimer);
        pressedCheckbox = null;
    }

    filters.addEventListener('pointerdown', event => {
        cancelPress();
        longPressedCheckbox = null;
        if (event.button !== 0 || !event.isPrimary) return;
        pressedCheckbox = checkboxFor(event.target);
        if (!pressedCheckbox) return;
        startX = event.clientX;
        startY = event.clientY;
        pressTimer = setTimeout(() => {
            longPressedCheckbox = pressedCheckbox;
            selectOnly(pressedCheckbox);
            cancelPress();
        }, 500);
    });

    filters.addEventListener('pointermove', event => {
        if (Math.hypot(event.clientX - startX, event.clientY - startY) > 10) cancelPress();
    });
    filters.addEventListener('pointerleave', cancelPress);
    document.addEventListener('pointerup', cancelPress);
    filters.addEventListener('pointercancel', () => {
        cancelPress();
        longPressedCheckbox = null;
    });
    filters.addEventListener('contextmenu', event => {
        if (pressedCheckbox || longPressedCheckbox) event.preventDefault();
    });
    filters.addEventListener('click', event => {
        const checkbox = checkboxFor(event.target);
        if (!checkbox || (!event.shiftKey && checkbox !== longPressedCheckbox)) return;
        event.preventDefault();
        longPressedCheckbox = null;
        // Wait for the browser to restore the checkbox after the cancelled click.
        setTimeout(() => selectOnly(checkbox), 0);
    });
});

/**
 * @param {HTMLInputElement} cb
 */
function hideNonPlaceholders(cb) {
    if (cb.checked) {
        document.querySelectorAll('tr.finalised').forEach(el => el.classList.add('collapsed'));
    } else {
        document.querySelectorAll('tr.finalised').forEach(el => el.classList.remove('collapsed'));
    }
}

/**
 * @param {HTMLTableRowElement} row
 */
function revealRow(row) {
    row.classList.remove("unrevealed");
}

/**
 * @param {Event} event
 * @param {HTMLTableCellElement} cell
 */
function revealPoints(event, cell) {
    if (!cell.classList.contains("extra-visible")) {
        event.stopPropagation();
        cell.classList.add("extra-visible");
    }
}
