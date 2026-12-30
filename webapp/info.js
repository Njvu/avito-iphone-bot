(function () {
  var hash = location.hash || '';
  var open = function () {
    document.documentElement.style.visibility = 'hidden';
    location.replace('/?v=app' + hash);
  };
  if (hash.indexOf('tgWebAppData') !== -1 || hash.indexOf('tgWebAppPlatform') !== -1) {
    open();
    return;
  }
  document.addEventListener('DOMContentLoaded', function () {
    if (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData) open();
  });
})();
