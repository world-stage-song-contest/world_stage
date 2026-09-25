document.addEventListener('DOMContentLoaded', () => {
    const details = document.getElementById('show-year-details');
    const runnerUp = document.getElementById('show-year-runner-up');
    const gap = document.getElementById('show-year-gap');
    const third = document.getElementById('show-year-third');
    const tables = document.querySelectorAll('.years-table');
    const phone = window.matchMedia(
        '(max-width: 600px), (max-height: 600px) and (pointer: coarse)'
    );
    details.checked = !phone.matches;
    runnerUp.checked = !phone.matches;

    function updateColumns() {
        tables.forEach(table => {
            table.classList.toggle('hide-detail', !details.checked);
            table.classList.toggle('hide-runner-up', !runnerUp.checked);
            table.classList.toggle('hide-gap', !gap.checked);
            table.classList.toggle('hide-third', !third.checked);
            const visibleColumns = Array.from(table.querySelectorAll('thead th'))
                .filter(header => getComputedStyle(header).display !== 'none').length;
            table.querySelectorAll('[colspan]').forEach(cell => {
                cell.colSpan = visibleColumns - 1;
            });
        });
    }

    [details, runnerUp, gap, third].forEach(control => {
        control.addEventListener('change', updateColumns);
    });
    phone.addEventListener('change', updateColumns);
    updateColumns();
});
