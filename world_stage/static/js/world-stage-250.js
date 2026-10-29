document.addEventListener('DOMContentLoaded', () => {
    const config = JSON.parse(document.getElementById('world-stage-250-data').textContent);
    const fieldset = document.getElementById('world-stage-250-ballot');
    const form = fieldset.closest('form');
    const yearSelect = document.getElementById('song-year');
    const countrySelect = document.getElementById('song-country');
    const countryOptions = [...countrySelect.options];
    const selection = document.getElementById('world-stage-250-selection');
    const selectionStatus = document.getElementById('world-stage-250-selection-status');
    const matches = document.getElementById('world-stage-250-matches');
    const songStatus = document.getElementById('world-stage-250-song-status');
    const isPool = config.kind === 'pool';
    const points = config.points;
    const maximum = isPool ? config.metadata.max_items : points.length;
    let selected = [...new Map(config.selected.map((song) => [song.id, song])).values()];
    let currentRequest = null;

    if (!isPool) {
        selected.sort((first, second) => second.score - first.score);
        selected = selected.slice(0, points.length);
    }

    function songName(song) {
        return `${song.artist} — ${song.title}`;
    }

    function songFlag(song) {
        const flag = document.createElement('img');
        flag.className = 'flag flag-image';
        flag.src = window.flagStaticUrl(song.country_id, 30);
        flag.width = 45;
        flag.height = 30;
        flag.alt = '';
        flag.draggable = false;
        return flag;
    }

    function songDetails(song) {
        const details = document.createElement('div');
        details.className = 'world-stage-250-song-details';
        const name = document.createElement('strong');
        name.textContent = songName(song);
        const country = document.createElement('span');
        country.textContent = `${song.country_name} · ${song.year_name}`;
        details.append(name, country);
        return details;
    }

    function button(text, label, action) {
        const control = document.createElement('button');
        control.type = 'button';
        control.textContent = text;
        control.setAttribute('aria-label', label);
        control.addEventListener('click', action);
        return control;
    }

    function updateAddButtons() {
        matches.querySelectorAll('button').forEach((control) => {
            const added = selected.some((song) => String(song.id) === control.dataset.songId);
            control.disabled = added || Boolean(maximum && selected.length >= maximum);
            control.textContent = added ? 'Added' : 'Add';
            control.setAttribute('aria-label', added
                ? `${control.dataset.songName} is already selected`
                : `Add ${control.dataset.songName}`);
        });
    }

    function focusSong(songId, controlName) {
        const row = document.getElementById(`selected-song-${songId}`);
        const control = row?.querySelector(`[data-control="${controlName}"]:not(:disabled)`)
            || row?.querySelector('button:not(:disabled)');
        control?.focus();
    }

    function moveSong(index, direction) {
        const song = selected[index];
        selected.splice(index, 1);
        selected.splice(index + direction, 0, song);
        renderSelection();
        focusSong(song.id, direction < 0 ? 'up' : 'down');
    }

    function renderSelection() {
        selection.replaceChildren();
        selected.forEach((song, index) => {
            const row = document.createElement('li');
            row.id = `selected-song-${song.id}`;
            const controls = document.createElement('div');
            controls.className = 'world-stage-250-song-controls';
            if (isPool) {
                row.append(songFlag(song), songDetails(song));
                const label = document.createElement('label');
                label.htmlFor = `song-${song.id}`;
                label.textContent = 'Points';
                const field = document.createElement('div');
                field.className = 'vote-field';
                const input = document.createElement('input');
                input.type = 'number';
                input.id = `song-${song.id}`;
                input.name = input.id;
                input.min = '0';
                input.max = config.metadata.max_points_per_item || config.metadata.total_points;
                input.step = '1';
                input.dataset.minScore = config.metadata.min_points_per_item ?? 1;
                input.dataset.control = 'points';
                input.value = song.score ?? 0;
                input.setAttribute('aria-label', `Points for ${songName(song)}`);
                input.addEventListener('input', () => {
                    song.score = input.value;
                    updatePoolRemaining();
                });
                const warning = document.createElement('span');
                warning.className = 'field-warning';
                warning.setAttribute('aria-hidden', 'true');
                warning.textContent = '⚠︎';
                field.append(input, warning);
                controls.append(label, field);
            } else {
                const score = document.createElement('span');
                score.className = 'world-stage-250-score';
                score.textContent = `${points[index]} points`;
                const input = document.createElement('input');
                input.type = 'hidden';
                input.name = `pts-${points[index]}`;
                input.value = song.id;
                row.append(score, songFlag(song), songDetails(song), input);
                const up = button('Up', `Move ${songName(song)} up`, () => moveSong(index, -1));
                up.dataset.control = 'up';
                up.disabled = index === 0;
                const down = button('Down', `Move ${songName(song)} down`, () => moveSong(index, 1));
                down.dataset.control = 'down';
                down.disabled = index === selected.length - 1;
                controls.append(up, down);
            }
            const remove = button('Remove', `Remove ${songName(song)}`, () => {
                selected.splice(index, 1);
                renderSelection();
                const next = selected[Math.min(index, selected.length - 1)];
                if (next) focusSong(next.id, 'remove');
                else yearSelect.focus();
            });
            remove.dataset.control = 'remove';
            controls.append(remove);
            row.append(controls);
            selection.append(row);
        });
        selectionStatus.classList.remove('error');
        selectionStatus.textContent = isPool
            ? `${selected.length} songs selected.`
            : `${selected.length} of ${points.length} songs selected. Use Up and Down to set their points.`;
        updateAddButtons();
        updatePoolRemaining();
    }

    async function loadSongs() {
        currentRequest?.abort();
        currentRequest = null;
        matches.replaceChildren();
        matches.setAttribute('aria-busy', 'false');
        songStatus.classList.remove('error');
        if (!yearSelect.value && !countrySelect.value) {
            songStatus.textContent = yearSelect.options.length > 1
                ? 'Select a year or country to find songs.'
                : 'No songs are available.';
            return;
        }
        const request = new AbortController();
        currentRequest = request;
        songStatus.textContent = 'Loading songs…';
        matches.setAttribute('aria-busy', 'true');
        const url = new URL(config.songsUrl, window.location.origin);
        if (yearSelect.value) url.searchParams.set('year', yearSelect.value);
        if (countrySelect.value) url.searchParams.set('country', countrySelect.value);
        try {
            const response = await fetch(url, {
                headers: {'Accept': 'application/json'},
                signal: request.signal,
            });
            if (!response.ok) throw new Error('Song request failed.');
            const payload = await response.json();
            if (currentRequest !== request) return;
            payload.songs.forEach((song) => {
                const row = document.createElement('li');
                const add = button('Add', `Add ${songName(song)}`, () => {
                    if (selected.some((item) => item.id === song.id)) return;
                    if (maximum && selected.length >= maximum) return;
                    selected.push({...song, score: 0});
                    renderSelection();
                    focusSong(song.id, isPool ? 'points' : 'up');
                });
                add.dataset.songId = song.id;
                add.dataset.songName = songName(song);
                row.append(songFlag(song), songDetails(song), add);
                matches.append(row);
            });
            songStatus.textContent = payload.songs.length ? '' : 'No songs match these filters.';
            updateAddButtons();
        } catch (error) {
            if (request.signal.aborted || currentRequest !== request) return;
            songStatus.classList.add('error');
            songStatus.textContent = 'Could not load songs. Change a filter to try again.';
        } finally {
            if (currentRequest === request) matches.setAttribute('aria-busy', 'false');
        }
    }

    function updateCountryOptions() {
        const selectedCountry = countrySelect.value;
        countrySelect.replaceChildren(...countryOptions.filter((option) =>
            !option.value || !yearSelect.value
            || option.dataset.years.split(',').includes(yearSelect.value)
        ));
        countrySelect.value = selectedCountry;
        if (countrySelect.selectedIndex < 0) countrySelect.value = '';
    }

    yearSelect.addEventListener('change', () => {
        updateCountryOptions();
        loadSongs();
    });
    countrySelect.addEventListener('change', loadSongs);
    window.clearVotes = () => {
        selected = [];
        renderSelection();
    };
    form.addEventListener('submit', (event) => {
        if (!isPool && selected.length !== points.length) {
            event.preventDefault();
            selectionStatus.textContent = `Select ${points.length} songs before you submit your vote.`;
            selectionStatus.classList.add('error');
            yearSelect.focus();
        }
    });
    renderSelection();
    updateCountryOptions();
    loadSongs();
});
