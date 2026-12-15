document.addEventListener('change', function (e) {
    if (!e.target.classList.contains('select-tipo-bloqueo')) {
        return;
    }
    var targetId = e.target.getAttribute('data-target-box');
    var box = targetId ? document.getElementById(targetId) : null;
    if (!box) {
        return;
    }
    if (e.target.value === 'temporal') {
        box.classList.remove('d-none');
    } else {
        box.classList.add('d-none');
    }
});