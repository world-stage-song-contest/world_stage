function initializeCalendarLink() {
    const form = document.getElementById('calendar-options');
    const feedInput = document.getElementById('calendar-feed-url');
    const subscribeLink = document.getElementById('calendar-subscribe');
    form.querySelector('button[type="submit"]').hidden = true;

    form.addEventListener('change', () => {
        const query = new URLSearchParams(new FormData(form)).toString();
        const feedUrl = new URL(feedInput.value);
        feedUrl.search = query;
        feedInput.value = feedUrl.href;
        subscribeLink.href = `webcal://${feedUrl.host}${feedUrl.pathname}${feedUrl.search}`;
        history.replaceState(null, '', `${location.pathname}?${query}`);
    });
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeCalendarLink);
} else {
    initializeCalendarLink();
}
