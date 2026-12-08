import { $, checked, val } from '../store.js';
import { licenseApps } from './licenses.js';
import { currentRegion, isDesktop, platformList, PLATFORM_NATIVE, PLATFORM_PWA, PLATFORM_WEBVIEW } from './platforms.js';
import { baseSteps, header } from './generate.js';
import { paymentTitleFeatures } from '../translations/translations.js';

/**
 * Deposit case matrix.
 *
 * Rules preserved from the legacy generator (do not "simplify" without a
 * requirement change):
 *  - wallet flows only exist for Apple Pay / Google Pay;
 *  - two saved-payment scenarios (after timer, after cancel) are both kept;
 *  - the cashier-return precheck runs once, in the first case of the matrix;
 *    checking the same button on every platform repeats one behaviour;
 *  - platform coverage counters reset on every generation;
 *  - a receipt adds valid/invalid/no-receipt variants without dropping cases.
 */

/**
 * Both underpayments derived from the requested sum: -1% and -15%.
 *
 * Integers only: the amount is floored, so a small request still produces a
 * real underpayment (10 -> 9.9 -> 9, never 10). One unit is the floor, so a
 * tiny or placeholder amount never yields zero or a negative value.
 */
export function underpaidAmounts(requestSum) {
  const requested = Number(requestSum);
  if (!Number.isFinite(requested) || requested <= 0) return null;
  const cut = (percent) => Math.max(1, Math.floor(requested - (requested * percent) / 100));
  return { onePercent: cut(1), fifteenPercent: cut(15) };
}

/**
 * Fill the underpayment fields when the request sum changes.
 *
 * The -1% case keeps the lower request (the cashier must see an underpayment),
 * the -15% case asks for the full sum and pays less. Every field stays
 * editable: the operator can overwrite any value after the calculation.
 */
export function syncUnderpayments(usd = false) {
  const source = usd ? val('usdAmount', 'USD_AMOUNT') : val('amount', 'AMOUNT');
  const sums = underpaidAmounts(source);
  if (!sums) return;
  $(usd ? 'usdUnderRequest' : 'underRequest').value = String(sums.onePercent);
  $(usd ? 'usdUnderPaid' : 'underPaid').value = String(sums.onePercent);
  if (!usd) {
    $('underRequest15').value = source;
    $('underPaid15').value = String(sums.fifteenPercent);
  }
}

export function generateWalletCases(wallet) {
  $('message').textContent = '';
  const region = currentRegion();
  const full = true;
  const change = $('amountChange').value === 'yes';
  const com = $('license').value === 'com';
  const qr = checked('qr');
  const receipt = checked('receipt');
  const cases = [];
  const used = new Set();
  const browsers = platformList(region);
  const amount = val('amount', 'AMOUNT');
  const scanners = $('qrScanner').value === 'both' ? ['camera', 'app'] : [$('qrScanner').value];
  let scanIndex = 0;

  /**
   * Two underpayments: -1% and -15% of the requested sum.
   *
   * Integers only: the amount is floored, so a small request still produces a
   * real underpayment (10 -> 9.9 -> 9, never 10). One unit is the floor, so a
   * tiny or placeholder amount never yields zero or a negative value.
   */
  function underpaidSums(requestSum) {
    const sums = underpaidAmounts(requestSum);
    return sums ? [sums.onePercent, sums.fifteenPercent] : null;
  }

  function pay(steps, platform, paid, currency, card) {
    if (wallet && !qr && !checked('oneClick')) {
      steps.push(
        'Открыть платёжное окно ' + wallet + '.',
        'Выбрать карту ' + card + ' в кошельке.',
        'Проверить платёжные данные и выполнить оплату на сумму ' + paid + ' ' + currency + '.',
        'Подтвердить оплату в кошельке. Убедиться, что результат оплаты отображается на исходной платформе.',
      );
      return;
    }
    if (qr && isDesktop(platform)) {
      const scanner = scanners[scanIndex++ % scanners.length];
      steps.push('Оставить QR-код открытым на экране компьютера.');
      steps.push(scanner === 'camera'
        ? 'Отсканировать QR-код обычной камерой телефона и открыть распознанную ссылку.'
        : 'Открыть платёжное приложение на телефоне и отсканировать QR-код встроенной камерой приложения.');
    } else if (qr && $('qrMobile').value === 'download') {
      steps.push(
        'Скачать QR-код на мобильное устройство.',
        'Открыть платёжное приложение и загрузить сохранённое изображение QR для распознавания.',
      );
    } else if (!isDesktop(platform) && (qr || checked('oneClick'))) {
      steps.push(
        'Нажать кнопку перехода в платёжное приложение.',
        'Убедиться, что именно по кнопке открылось нужное платёжное приложение.',
      );
    } else if (!wallet) {
      steps.push('Скопировать необходимые платёжные реквизиты и использовать их для перевода.');
    }
    if (wallet) {
      steps.push('Открыть платёжное окно ' + wallet + '.', 'Выбрать карту ' + card + ' в кошельке.');
    }
    steps.push('Проверить платёжные данные и выполнить оплату на сумму ' + paid + ' ' + currency + '.');
    if (wallet) {
      steps.push('Подтвердить оплату в кошельке. Убедиться, что результат оплаты отображается на исходной платформе.');
    }
  }

  function add(platform, kind, usd = false, underLabel = '') {
    const card = !wallet ? ''
      : $('cardNetwork').value === 'both'
        ? (cases.length === 0 ? 'Visa' : 'Mastercard')
        : $('cardNetwork').value === 'visa' ? 'Visa' : 'Mastercard';

    // The two underpayments have their own request/paid pair: the -1% case
    // requests the full sum and pays 1% less, the -15% case does the same at
    // 15%. A lower request would make the case a plain deposit, not an
    // underpayment.
    const minor = kind === 'under15';
    const underPaidId = minor ? 'underPaid15' : 'underPaid';
    let sum = amount;
    if (kind === 'over') {
      sum = val(usd ? 'usdOverRequest' : 'overRequest', usd ? 'USD_OVER_REQUEST_AMOUNT' : 'OVER_REQUEST_AMOUNT');
    } else if (kind === 'under' || kind === 'under15') {
      sum = val(usd ? 'usdAmount' : 'amount', usd ? 'USD_AMOUNT' : 'AMOUNT');
    } else if (usd) {
      sum = val('usdAmount', 'USD_AMOUNT');
    }
    const currency = usd ? 'USD' : region.currency;

    let paid = sum;
    if (kind === 'over') paid = val(usd ? 'usdOverPaid' : 'overPaid', usd ? 'USD_OVERPAY_ACTUAL_AMOUNT' : 'OVERPAY_ACTUAL_AMOUNT');
    // Every underpayment reads its own pair; both stay editable in the form.
    if (kind === 'under' || kind === 'under15') paid = val(usd ? 'usdUnderPaid' : underPaidId,
      usd ? 'USD_UNDERPAY_ACTUAL_AMOUNT' : 'UNDERPAY_ACTUAL_AMOUNT');

    const steps = baseSteps(platform, usd, kind === 'balance');
    // Where the provider page has just opened: the cashier-return precheck
    // belongs there, before any payment step.
    const providerIndex = steps.length;
    let pre = wallet ? 'На тестовом устройстве настроен ' + wallet + ' и добавлена карта ' + card + '.' : '';
    // The balance is a device fact, not a request parameter: the header carries
    // the card balance and the request must be above it.
    let balance = null;
    if (kind === 'balance') {
      const requested = Number(sum);
      balance = Number.isFinite(requested) && requested > 1
        ? String(Math.max(1, Math.floor(requested / 2)))
        : '1';
      pre += ' На тестовой карте ' + card + ' остаток ' + balance + ' ' + currency + '.';
    }

    const returnsFromWallet = !isDesktop(platform)
      && ((qr && $('qrMobile').value === 'button') || checked('oneClick'))
      && (kind === 'expiry' || kind === 'before' || (qr && $('qrMobile').value === 'download'));

    if (returnsFromWallet) {
      steps.push(
        'Нажать кнопку перехода в платёжное приложение.',
        'Убедиться, что именно по кнопке открылось нужное платёжное приложение.',
        'Не выполнять оплату. Вернуться из платёжного приложения к исходной платёжной форме на тестируемой платформе и убедиться, что заявка доступна.',
      );
    }

    if (wallet && !qr && !checked('oneClick') && (kind === 'expiry' || kind === 'before')) {
      steps.push(
        'Открыть платёжное окно ' + wallet + '.',
        'Выбрать карту ' + card + ' в кошельке.',
        'Не подтверждать оплату в кошельке.',
        kind === 'expiry' ? 'Дождаться окончания таймера заявки.' : 'Вернуться к заявке и отменить её кнопкой отмены.',
        'Попробовать подтвердить оплату исходной заявки в кошельке после отмены или окончания таймера. Не создавать новую заявку. Если оплата недоступна, зафиксировать причину и проверить отсутствие списания; оставшиеся шаги оплаты не выполнять.',
      );
    } else if (kind === 'balance') {
      steps.push(
        'Открыть платёжное окно ' + wallet + '.',
        'Выбрать карту ' + card + ' в кошельке.',
        'Попробовать выполнить оплату на сумму заявки. Убедиться, что кошелёк или банк отклоняет операцию из-за недостатка средств на карте, и зафиксировать сумму остатка карты и текст отказа.',
        'Не пополнять карту, не менять сумму заявки и не пытаться оплатить повторно.',
        'Вернуться к платёжной форме провайдера и убедиться, что заявка осталась в статусе pending.',
      );
    } else if (kind === 'expiry' || kind === 'before') {
      pre += (pre ? ' ' : '') + 'Сохранить платёжные данные ДО '
        + (kind === 'expiry' ? 'окончания таймера' : 'отмены заявки') + '.';
      const savedHint = qr ? ' и QR-код'
        : checked('oneClick') && !isDesktop(platform) ? ' и платёжную ссылку' : '';
      steps.push('До ' + (kind === 'expiry' ? 'окончания таймера' : 'отмены заявки')
        + ' сохранить реквизиты' + savedHint + ' для последующей оплаты.');
      steps.push(kind === 'expiry'
        ? 'Не оплачивать заявку до окончания таймера. Дождаться его завершения и показать состояние страницы.'
        : 'Отменить заявку кнопкой отмены и подтвердить отмену, если требуется.');
      steps.push('После ' + (kind === 'expiry' ? 'окончания таймера' : 'отмены')
        + ' выполнить оплату на сумму ' + paid + ' ' + currency
        + ' по заранее сохранённым платёжным данным. Если оплата недоступна, зафиксировать причину.');
    } else {
      pay(steps, platform, paid, currency, card);
    }

    if (kind === 'over' || kind === 'under' || kind === 'under15') {
      steps.push('Фактическая сумма должна быть ' + (kind === 'over' ? 'больше' : 'меньше') + ' суммы заявки.');
    }
    if (kind === 'under' || kind === 'under15') {
      // Say the exact amount once: the tester must not recompute the percentage.
      steps.push('Фактическая сумма недоплаты: ' + paid + ' ' + currency + '.');
    }
    const h2h = $('integration').value === 'H2H';
    const special = ['after', 'before', 'expiry'].includes(kind);
    // A declined payment returns nothing to the cashier: the case ends where
    // the refusal is shown, so no cashier steps follow.
    if (kind !== 'balance') {
      if (kind === 'after') {
        steps.push('Сразу после перевода вернуться ' + (h2h ? 'в кассу' : 'к платёжной форме провайдера')
          + ' и нажать кнопку отмены. Подтвердить отмену, если требуется. Если кнопка уже недоступна, показать это на видео.');
      } else {
        steps.push(h2h ? 'Вернуться в кассу.' : 'Вернуться к платёжной форме провайдера.');
      }
    }

    const receiptIndex = steps.length;
    if (kind === 'balance') {
      steps.push('Убедиться, что списание по карте не произошло и заявка в кассе осталась неоплаченной.');
    } else if (kind === 'expiry') {
      steps.push('После фактической оплаты подождать и убедиться, что форма с истёкшим таймером не реагирует на оплату. Затем самостоятельно вернуться в кассу.');
    } else if (h2h) {
      steps.push(special
        ? 'Если после отмены или окончания таймера кнопка «Я оплатил» остаётся доступна, нажать её. Если кнопка недоступна, показать состояние кассы на видео.'
        : 'Нажать кнопку «Я оплатил».');
    } else {
      if (!special) steps.push('Нажать кнопку подтверждения оплаты, если она предусмотрена.');
      steps.push('Дождаться завершения обработки оплаты и возврата в кассу.');
    }

    const titles = {
      regular: 'успешный депозит',
      over: 'переплата',
      under: 'недоплата 1%',
      under15: 'недоплата 15%',
      balance: 'сумма больше баланса карты',
      expiry: 'оплата после окончания таймера',
      before: 'отмена, затем оплата',
      after: 'оплата, затем отмена',
    };
    const features = paymentTitleFeatures.filter(([step]) => steps.includes(step));
    const paymentFeatures = features.map((feature) => (qr && feature === paymentTitleFeatures[3] ? 'QR: ' : '') + feature[1]);
    if (qr && (kind === 'expiry' || kind === 'before')) paymentFeatures.push('QR: оплата по сохранённым платёжным данным');
    const paymentFeature = paymentFeatures.join(' + ');

    cases.push({
      title: (wallet ? wallet + ' / ' + card + ' - ' : '') + platform + ' - ' + (usd ? 'USD + ' : '') + titles[kind]
        + ((kind === 'under' && underLabel) ? ' ' + underLabel : '')
        + (paymentFeature ? ' + ' + paymentFeature : ''),
      platform, sum: balance ?? sum, currency, usd, steps, pre, receiptIndex, providerIndex, kind, card, underLabel,
    });
    used.add(platform);
  }

  // A second underpayment with the same requested sum, at -15%: one platform
  // gets -1%, the next free platform gets -15%. A platform that already has a
  // regular case keeps it - an ordinary flow is mandatory - so the second
  // underpayment goes to a platform that has no case yet; only when none is
  // left does it become an extra case on the first browser. It never reuses
  // the platform that already carries the -1% case: that would duplicate the
  // same scenario on one platform instead of widening coverage.
  // -15% only needs a platform when no app shell carries it: with a WebView
  // (or PWA) licence the shell already shows the second underpayment.
  function addSecondUnderpayment(usd) {
    if (cases.some((item) => item.kind === 'under15')) return;
    const hasUnder = (platform) => cases.some((item) => item.platform === platform
      && (item.kind === 'under' || item.kind === 'under15' || item.kind === 'over'));
    const platform = browsers.find((item) => !used.has(item))
      || browsers.find((item) => !hasUnder(item))
      || browsers.find((item) => !cases.some((entry) => entry.platform === item && (entry.kind === 'under' || entry.kind === 'under15')))
      || browsers[0];
    add(platform, 'under15', usd, '(-15%)');
  }

  if (wallet) {
    browsers.forEach((platform) => add(platform, 'regular'));
    if (change) {
      // Android is the desktop-less platform here; the cashier overpayment
      // needs an editable amount and takes the browser flow.
      add(browsers[0], 'over', com);
      add(browsers[1], 'under');
    } else if (com) {
      add(browsers[0], 'regular', true);
    }
    // A wallet card has a limit: the requested sum must be above the balance
    // of the card stored in the wallet (runs on the last free platform).
    add(browsers.find((platform) => !used.has(platform)) || browsers[browsers.length - 1], 'balance', com);
    if (checked('timer')) add(browsers[0], 'expiry');
    if (checked('cancel')) {
      add(browsers[0], 'before');
      add(browsers[1], 'after');
    }
  } else {
    add(browsers[0], 'regular');
    const apps = licenseApps();
    // Amount-change scenarios: the native app pays 1% less, the WebView 15%
    // less, and the desktop (or the PWA shell when there is no desktop flow)
    // overpays. The underpayment is the only type that goes to an app shell.
    const shells = {};
    if (apps.native) shells[PLATFORM_NATIVE] = 'regular';
    if (apps.pwa) shells[PLATFORM_PWA] = 'regular';
    if (apps.webview) shells[PLATFORM_WEBVIEW] = 'regular';
    const shellsInOrder = Object.keys(shells);
    // -1% needs a real native app; without one a browser carries it.
    const underPlatform = apps.native ? PLATFORM_NATIVE : null;
    if (change && !underPlatform) add(browsers[0], 'under', com);
    else if (change) shells[underPlatform] = 'under';
    else if (com) add(underPlatform || browsers[0], 'regular', true);
    if (change) {
      // -15% goes to the WebView when the licence has one; otherwise the PWA
      // shell stands in for it. The overpayment belongs to the desktop flow.
      const minorPlatform = apps.webview ? PLATFORM_WEBVIEW : apps.pwa ? PLATFORM_PWA : null;
      if (minorPlatform) shells[minorPlatform] = 'under15';
      add(browsers.find(isDesktop) || browsers[0], 'over', com);
    }

    const scenarios = [];
    if (checked('timer')) scenarios.push('expiry');
    if (checked('cancel')) scenarios.push('before', 'after');
    scenarios.forEach((kind) => {
      // Reserve desktop QR coverage for an ordinary payment to exercise scanning.
      const candidates = browsers.filter((platform) => !qr || !isDesktop(platform));
      add(candidates.find((platform) => !used.has(platform)) || candidates[0], kind);
    });
    browsers.forEach((platform) => { if (!used.has(platform)) add(platform, 'regular'); });
    shellsInOrder.forEach((platform) => add(platform, shells[platform]));
  }

  // Only the cashier matrix splits -1%/-15% between app shells. A wallet has no
  // app shell, so it keeps the single -1% case the wallet rules produce.
  if (change && !wallet) addSecondUnderpayment(com && !wallet);

  // One case checks the button: repeating it on every platform tests the same
  // behaviour several times and used to add a duplicate case of its own.
  if ($('integration').value === 'HPP' && checked('returnToCashier') && cases.length) {
    cases[0].steps.splice(cases[0].providerIndex, 0,
      'Нажать кнопку «Вернуться в кассу».',
      'Убедиться, что касса открыта на исходной платформе, пользователю отображается pending popup и пользователь остался авторизован.',
      'Повторить необходимые действия для возврата на страницу провайдера.');
  }

  if (qr) {
    const desktop = wallet ? browsers.find(isDesktop) : 'Desktop ' + region.desktop[0];
    while (scanIndex < scanners.length) add(desktop, 'regular');
  }

  if (receipt) {
    cases[0].steps.splice(cases[0].receiptIndex, 0, 'Загрузить валидный чек выполненного перевода и убедиться, что он принят.');
    let eligible = cases.filter((item, i) => i > 0 && ['regular', 'over', 'under'].includes(item.kind));
    while (eligible.length < 3) {
      add(wallet ? browsers[browsers.length - 1] : 'Desktop ' + region.desktop[0], 'regular');
      eligible = cases.filter((item, i) => i > 0 && ['regular', 'over', 'under'].includes(item.kind));
    }
    // Keep underpayment with a valid receipt; assign the overpayment to the
    // no-receipt flow. `under`/`over` follow the app (under) / WebView (over)
    // split above, so the same platform keeps the same scenario type.
    const without = eligible.find((item) => item.kind === 'under' || item.kind === 'under15')
      || eligible.find((item) => item.kind === 'regular');
    const invalid = eligible.find((item) => item !== without && item.kind === 'regular' && isDesktop(item.platform) && !item.usd)
      || eligible.find((item) => item !== without && item.kind === 'regular' && !item.usd)
      || eligible.find((item) => item !== without && item.kind !== 'under' && item.kind !== 'under15');
    eligible.forEach((item) => {
      if (item === without) {
        // Remove form confirmation and waiting: return to cashdesk without a receipt.
        item.steps = item.steps.slice(0, item.receiptIndex - 1);
        item.steps.push('После оплаты, не загружая чек, вернуться в кассу.');
        item.title += ' + без загрузки обязательного чека';
      } else if (item === invalid) {
        item.steps = item.steps.slice(0, item.receiptIndex);
        item.steps.push('Загрузить невалидный чек - чек от другой операции, не соответствующий текущему платежу.');
        item.steps.push('Попробовать подтвердить оплату'
          + ($('integration').value === 'H2H'
            ? ' кнопкой «Я оплатил»'
            : ' кнопкой подтверждения на странице провайдера, если она предусмотрена')
          + '. Показать на видео реакцию формы и отображаемое сообщение.');
        item.steps.push('Не заменять чек валидным. Вернуться в кассу.');
        item.title = item.title.replace('успешный депозит', 'оплата') + ' + невалидный чек';
      } else {
        item.steps.splice(item.receiptIndex, 0, 'Загрузить валидный чек выполненного перевода и убедиться, что он принят.');
        item.title += ' + валидный чек';
      }
    });
  }

  if (wallet === 'Google Pay') {
    // Cover the signed-out Google state once on desktop; site login is independent.
    const signedOut = cases.find((item) => item.platform === 'Desktop Chrome' && item.kind === 'regular');
    cases.forEach((item) => {
      if (item === signedOut) {
        item.pre += ' Пользователь не авторизован в аккаунте Google в тестируемом браузере. Авторизация на сайте выполняется отдельно.';
        item.title += ' + без авторизации в Google';
        const index = item.steps.findIndex((step) => step === 'Открыть платёжное окно Google Pay.');
        item.steps.splice(index + 1, 0, 'Проверить предложение войти в аккаунт Google. Выполнить вход в тестовый Google-аккаунт и продолжить оплату выбранной картой. Если продолжение недоступно, зафиксировать результат и не выполнять оставшиеся шаги оплаты.');
      } else {
        item.pre += ' Пользователь авторизован в аккаунте Google, используемом для Google Pay.';
      }
    });
  }

  // Every return-to-cashier step must be followed by a pending-popup check.
  cases.forEach((item) => {
    item.steps = item.steps.flatMap((step, i) => {
      const returnsToCashier = /вернуться в кассу|возврата в кассу/i.test(step);
      const alreadyChecked = (item.steps[i + 1] || '').includes('pending popup');
      return returnsToCashier && !alreadyChecked
        ? [step, 'Убедиться, что касса открыта и пользователю отображается pending popup.']
        : [step];
    });
  });

  return cases.map((item) => ({
    title: item.title,
    text: header(item.platform, item.sum, item.currency, { usd: item.usd })
      .concat(wallet ? ['Wallet: ' + wallet, 'Card: ' + item.card] : [])
      .join('\n')
      + (item.pre ? '\n\nПредусловие: ' + item.pre : '')
      + '\n\n' + item.steps.map((step, i) => 'Шаг ' + (i + 1) + ' - ' + step).join('\n')
      + '\n\nПросьба записать видео полного флоу от шага 1 до шага ' + item.steps.length + '.'
      + (qr && isDesktop(item.platform)
        ? ' Просим включить в видеозапись экран мобильного телефона: момент сканирования QR-кода и весь последующий процесс оплаты.'
        : ''),
  }));
}
