// Old bookmarks contain fragments, which the browser never sends to the server.
function followArchivedReportLink() {
  const link = document.querySelector('a.report-history-link:target');
  if (link) location.replace(link.href);
}
window.addEventListener('hashchange', followArchivedReportLink);
followArchivedReportLink();
