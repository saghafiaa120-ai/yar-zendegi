const root = document.documentElement;
const themeButtons = document.querySelectorAll('.theme');
const prefersDark = matchMedia('(prefers-color-scheme: dark)').matches;
let storedTheme;
try { storedTheme = localStorage.getItem('zendegios-theme'); } catch {}

function setTheme(dark) {
  root.dataset.theme = dark ? 'dark' : 'light';
  themeButtons.forEach((button) => {
    button.setAttribute('aria-pressed', String(dark));
  });
}

setTheme(storedTheme ? storedTheme === 'dark' : prefersDark);
themeButtons.forEach((button) => {
  button.hidden = false;
  button.addEventListener('click', () => {
    const dark = root.dataset.theme !== 'dark';
    setTheme(dark);
    try { localStorage.setItem('zendegios-theme', root.dataset.theme); } catch {}
  });
});

const jalaliFields = document.querySelectorAll('[data-jalali-field]');
if (jalaliFields.length) {
  const popup = document.createElement('section');
  popup.id = 'jalali-picker';
  popup.className = 'date-popup';
  popup.setAttribute('role', 'dialog');
  popup.setAttribute('aria-label', 'تقویم شمسی');
  popup.hidden = true;
  const chevron = (path) => '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' + path + '"/></svg>';
  popup.innerHTML = '<header class="date-toolbar"><button type="button" class="icon-button" aria-label="ماه قبل">' + chevron('m9 6 6 6-6 6') + '</button><strong aria-live="polite"></strong><button type="button" class="icon-button" aria-label="ماه بعد">' + chevron('m15 6-6 6 6 6') + '</button></header><div class="date-week" aria-hidden="true"><span>ش</span><span>ی</span><span>د</span><span>س</span><span>چ</span><span>پ</span><span>ج</span></div><div class="date-days"></div>';
  document.body.append(popup);
  const [previous, next] = popup.querySelectorAll('.date-toolbar button');
  const monthLabel = popup.querySelector('strong');
  const days = popup.querySelector('.date-days');
  const faDay = new Intl.NumberFormat('fa-IR', { useGrouping: false });
  let active;
  let year;
  let month;
  let token = 0;

  function parseJalaliText(raw) {
    const digits = raw.trim().replace(/[۰-۹٠-٩]/g, (char) => String(char.charCodeAt(0) & 15));
    const match = digits.match(/^([0-9]{4})[/-]([0-9]{1,2})[/-]([0-9]{1,2})$/);
    if (!match || Number(match[1]) < 1200 || Number(match[1]) > 1600 ||
        Number(match[2]) < 1 || Number(match[2]) > 12 || Number(match[3]) < 1 || Number(match[3]) > 31) return '';
    return [match[1], match[2].padStart(2, '0'), match[3].padStart(2, '0')].join('/');
  }

  function positionPopup() {
    if (!active) return;
    const rect = active.trigger.getBoundingClientRect();
    const width = popup.offsetWidth;
    const height = popup.offsetHeight;
    const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
    const top = rect.bottom + height + 12 <= window.innerHeight ? rect.bottom + 5 : Math.max(8, rect.top - height - 5);
    popup.style.left = left + 'px';
    popup.style.top = top + 'px';
  }

  function adjacentMonth(step) {
    const index = year * 12 + month - 1 + step;
    return [Math.floor(index / 12), index % 12 + 1];
  }

  function monthAvailable(candidate) {
    const [y, m] = candidate;
    const key = y + '/' + String(m).padStart(2, '0');
    const { min, max } = active.input.dataset;
    return y >= 1200 && y <= 1600 && (!min || key >= min.slice(0, 7)) && (!max || key <= max.slice(0, 7));
  }

  async function renderJalaliMonth() {
    const version = ++token;
    monthLabel.textContent = 'در حال بارگذاری…';
    days.replaceChildren();
    previous.disabled = !monthAvailable(adjacentMonth(-1));
    next.disabled = !monthAvailable(adjacentMonth(1));
    positionPopup();
    const url = new URL(active.field.dataset.url, window.location.href);
    url.searchParams.set('year', year);
    url.searchParams.set('month', month);
    try {
      const response = await fetch(url);
      if (!response.ok || response.redirected) throw new Error('Date picker unavailable');
      const result = await response.json();
      if (version !== token || !active) return;
      monthLabel.textContent = result.label;
      for (let index = 0; index < result.offset; index++) days.append(document.createElement('span'));
      const selected = parseJalaliText(active.input.value);
      const { min, max } = active.input.dataset;
      for (let day = 1; day <= result.days; day++) {
        const key = [year, month, day].map((value) => String(value).padStart(2, '0')).join('/');
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = faDay.format(day);
        button.setAttribute('aria-label', faDay.format(day) + ' ' + result.label);
        button.setAttribute('aria-pressed', String(key === selected));
        if (key === active.field.dataset.today) button.classList.add('date-today');
        button.disabled = Boolean((min && key < min) || (max && key > max));
        button.addEventListener('click', () => {
          active.input.value = key.replace(/[0-9]/g, (digit) => faDay.format(Number(digit)));
          active.input.dispatchEvent(new Event('input', { bubbles: true }));
          active.input.dispatchEvent(new Event('change', { bubbles: true }));
          closePicker(true);
        });
        days.append(button);
      }
      positionPopup();
    } catch {
      if (version === token && active) {
        monthLabel.textContent = 'تاریخ را دستی وارد کن.';
        positionPopup();
      }
    }
  }

  function closePicker(focus = false) {
    if (!active) return;
    const { trigger } = active;
    active = undefined;
    token++;
    trigger.setAttribute('aria-expanded', 'false');
    popup.hidden = true;
    if (focus) trigger.focus();
  }

  for (const field of jalaliFields) {
    const input = field.querySelector('input');
    const trigger = field.querySelector('.date-open');
    trigger.hidden = false;
    trigger.addEventListener('click', () => {
      const alreadyOpen = active && active.field === field;
      closePicker();
      if (alreadyOpen) return;
      active = { field, input, trigger };
      const initial = parseJalaliText(input.value) || field.dataset.today;
      [year, month] = initial.split('/').slice(0, 2).map(Number);
      trigger.setAttribute('aria-expanded', 'true');
      popup.hidden = false;
      renderJalaliMonth();
      popup.tabIndex = -1;
      popup.focus({ preventScroll: true });
    });
  }
  for (const [control, step] of [[previous, -1], [next, 1]]) {
    control.addEventListener('click', () => {
      [year, month] = adjacentMonth(step);
      renderJalaliMonth();
    });
  }
  document.addEventListener('pointerdown', (event) => {
    if (active && !popup.contains(event.target) && !active.field.contains(event.target)) closePicker();
  });
  document.addEventListener('keydown', (event) => {
    if (active && event.key === 'Escape') closePicker(true);
  });
  window.addEventListener('resize', positionPopup);
  window.addEventListener('scroll', positionPopup, true);
}

document.querySelectorAll('[data-course-filter]').forEach((form) => {
  const course = form.elements.course_id;
  const options = form.querySelectorAll('option[data-course]');
  function filterOptions() {
    options.forEach((option) => {
      const available = option.dataset.course === course.value;
      option.hidden = !available;
      option.disabled = !available;
      if (!available && option.selected) option.parentElement.value = '';
    });
  }
  course.addEventListener('change', filterOptions);
  filterOptions();
});

document.querySelectorAll('[data-outcome]').forEach((form) => {
  const { status, minutes, focus, energy, mastery } = form.elements;
  function adjustOutcome() {
    const missed = status.value === 'missed';
    minutes.required = !missed;
    for (const control of [minutes, focus, energy, mastery]) control.disabled = missed;
  }
  status.addEventListener('change', adjustOutcome);
  adjustOutcome();
});

const photoForm = document.querySelector('.photo-upload');
if (photoForm) {
  const input = photoForm.elements.photo;
  const save = photoForm.querySelector('.photo-save');
  const feedback = photoForm.querySelector('.photo-feedback');
  const frame = photoForm.closest('.photo-frame');
  const preview = frame.querySelector('[data-photo-preview]');
  const placeholder = frame.querySelector('.photo-placeholder');
  const original = preview.getAttribute('src');
  let previewUrl;
  save.hidden = true;

  input.addEventListener('change', () => {
    if (previewUrl) URL.revokeObjectURL(previewUrl);
    previewUrl = undefined;
    preview.classList.remove('is-preview');
    const file = input.files[0];
    const allowed = file && (!file.type || ['image/jpeg', 'image/png', 'image/webp'].includes(file.type));
    if (!allowed || file.size > 8 * 1024 * 1024) {
      preview.hidden = !original;
      placeholder.hidden = Boolean(original);
      if (original) preview.src = original;
      else preview.removeAttribute('src');
      feedback.textContent = file ? 'تصویر JPG، PNG یا WebP تا ۸ مگابایت انتخاب کنید.' : '';
      input.value = '';
      save.hidden = true;
      return;
    }
    previewUrl = URL.createObjectURL(file);
    preview.src = previewUrl;
    preview.hidden = false;
    placeholder.hidden = true;
    save.hidden = false;
    feedback.textContent = file.name;
    requestAnimationFrame(() => preview.classList.add('is-preview'));
  });
}

const timerClock = document.querySelector('.timer-clock');
if (timerClock && timerClock.dataset.running === 'yes') {
  const initial = Number(timerClock.dataset.elapsed);
  const started = Date.now();
  const twoDigits = new Intl.NumberFormat('fa-IR', { minimumIntegerDigits: 2, useGrouping: false });
  const renderTimer = () => {
    const elapsed = initial + Math.max(0, Math.floor((Date.now() - started) / 1000));
    timerClock.textContent = [Math.floor(elapsed / 3600), Math.floor(elapsed / 60) % 60, elapsed % 60]
      .map((value) => twoDigits.format(value)).join(':');
  };
  window.setInterval(renderTimer, 250);
}

const downloadChart = document.querySelector('#download-chart');
const reportChart = document.querySelector('[data-chart-period]');
if (downloadChart && reportChart) {
  downloadChart.hidden = false;
  downloadChart.addEventListener('click', async () => {
    const rows = [...reportChart.querySelectorAll('.chart-row')].map((row) => ({
      label: row.querySelector('time').textContent,
      planned: Number(row.dataset.planned),
      actual: Number(row.dataset.actual)
    }));
    await document.fonts.load('600 18px Vazirmatn');
    const chart = document.createElement('canvas');
    chart.width = 920;
    chart.height = 156 + rows.length * 52;
    const ctx = chart.getContext('2d');
    ctx.fillStyle = '#fffdf6';
    ctx.fillRect(0, 0, chart.width, chart.height);
    ctx.font = '700 26px Vazirmatn, sans-serif';
    ctx.direction = 'rtl';
    ctx.textAlign = 'right';
    ctx.fillStyle = '#252c1d';
    ctx.fillText('یار زندگی · برنامه و مطالعهٔ واقعی', 878, 48);
    ctx.font = '600 17px Vazirmatn, sans-serif';
    ctx.fillText('برنامه', 856, 89);
    ctx.fillText('مطالعهٔ واقعی', 729, 89);
    ctx.fillText('واحد: دقیقه', 500, 89);
    const plannedColor = '#ab9a4f';
    const actualColor = '#6e884d';
    for (const [x, color] of [[864, plannedColor], [738, actualColor]]) {
      ctx.fillStyle = color;
      ctx.fillRect(x, 76, 14, 14);
    }
    const numbers = new Intl.NumberFormat('fa-IR', { maximumFractionDigits: 2 });
    const peak = Math.max(.02, ...rows.flatMap(({ planned, actual }) => [planned, actual]));
    rows.forEach(({ label, planned, actual }, index) => {
      const top = 120 + 52 * index;
      ctx.fillStyle = '#dbded0';
      ctx.fillRect(42, top - 7, 836, 1);
      ctx.fillStyle = '#252c1d';
      ctx.fillText(label, 878, top + 23);
      for (const [offset, color, value] of [[0, plannedColor, planned], [21, actualColor, actual]]) {
        const width = (value / peak) * 520;
        ctx.fillStyle = color;
        ctx.fillRect(675 - width, top + offset, width, 15);
        ctx.fillStyle = '#252c1d';
        ctx.fillText(numbers.format(value), 666 - width, top + offset + 13);
      }
    });
    chart.toBlob((blob) => {
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'yar-zendegi-report-' + reportChart.dataset.chartPeriod + '.png';
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }, 'image/png');
  });
}

const homeworkAlert = document.querySelector('[data-homework-feed]');
if (homeworkAlert) {
  const summary = homeworkAlert.querySelector('[data-homework-summary]');
  const notificationButton = document.querySelector('[data-homework-notifications]');
  const notificationStatus = document.querySelector('[data-notification-status]');
  const supported = 'Notification' in window;
  const account = homeworkAlert.dataset.homeworkUser;
  const enabledKey = 'yar-homework-notify-' + account;
  const seenKey = 'yar-homework-seen-' + account;
  const digits = new Intl.NumberFormat('fa-IR');
  let enabled = false;
  let seen = [];
  let fetching = false;
  try {
    enabled = localStorage.getItem(enabledKey) === 'yes';
    seen = JSON.parse(localStorage.getItem(seenKey) || '[]');
    if (!Array.isArray(seen)) seen = [];
  } catch {}
  enabled = enabled && supported && Notification.permission === 'granted';

  function showNotificationSetting() {
    if (!notificationButton) return;
    notificationButton.hidden = !supported || Notification.permission === 'denied';
    notificationButton.textContent = enabled ? 'خاموش کردن اعلان مرورگر' : 'فعال کردن اعلان مرورگر';
    notificationStatus.textContent = !supported ? 'این مرورگر اعلان را پشتیبانی نمی‌کند.'
      : Notification.permission === 'denied' ? 'اجازهٔ اعلان در تنظیمات مرورگر بسته است.'
      : enabled ? 'اعلان مرورگر فعال است.' : '';
  }

  async function checkHomework() {
    if (fetching) return;
    fetching = true;
    try {
      const response = await fetch(homeworkAlert.dataset.homeworkFeed, { headers: { Accept: 'application/json' } });
      if (!response.ok || response.redirected) return;
      const reminders = await response.json();
      homeworkAlert.hidden = !reminders.length;
      const message = reminders.length ? digits.format(reminders.length) + ' تکلیف نیاز به توجه دارد.' : '';
      if (summary.textContent !== message) summary.textContent = message;
      if (!supported || !enabled || Notification.permission !== 'granted') return;
      try {
        const latest = JSON.parse(localStorage.getItem(seenKey) || '[]');
        if (Array.isArray(latest)) seen = [...new Set([...seen, ...latest])];
      } catch {}
      const fresh = reminders.filter((reminder) => !seen.includes(reminder.key));
      if (!fresh.length) return;
      const first = fresh[0];
      const notification = new Notification('یادآوری تکلیف · یار زندگی', {
        body: first.title + ' · ' + first.course + (fresh.length > 1 ? ' و ' + digits.format(fresh.length - 1) + ' تکلیف دیگر' : ''),
        lang: 'fa', dir: 'rtl', tag: 'yar-homework-' + first.key
      });
      notification.onclick = () => {
        window.focus();
        window.location.assign(first.url);
        notification.close();
      };
      seen = [...seen, ...fresh.map((reminder) => reminder.key)].slice(-100);
      try { localStorage.setItem(seenKey, JSON.stringify(seen)); } catch {}
    } catch {
      // The next check can recover from a temporary connection or notification failure.
    } finally {
      fetching = false;
    }
  }

  if (notificationButton) {
    showNotificationSetting();
    notificationButton.addEventListener('click', async () => {
      if (enabled) enabled = false;
      else {
        try { enabled = await Notification.requestPermission() === 'granted'; } catch { enabled = false; }
      }
      try { localStorage.setItem(enabledKey, enabled ? 'yes' : 'no'); } catch {}
      showNotificationSetting();
      if (enabled) checkHomework();
    });
  }
  checkHomework();
  window.setInterval(checkHomework, 45000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkHomework(); });
}

document.querySelectorAll('[data-practice-form]').forEach((form) => {
  const origin = form.querySelector('[data-origin]');
  if (!origin) return;
  const kindField = form.querySelector('[data-kind-field]');
  const hints = form.querySelectorAll('[data-origin-hint]');
  function syncOrigin() {
    const local = origin.value === 'local';
    if (kindField) {
      kindField.hidden = !local;
      const select = kindField.querySelector('select');
      if (select) select.disabled = !local;
    }
    hints.forEach((hint) => { hint.hidden = hint.dataset.originHint !== origin.value; });
  }
  origin.addEventListener('change', syncOrigin);
  syncOrigin();
});
