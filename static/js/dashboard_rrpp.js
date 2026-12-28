document.addEventListener('DOMContentLoaded', function () {
    const formCortesia = document.getElementById('formCortesiaAdmin');
    if (formCortesia) {
        formCortesia.addEventListener('submit', function (e) {
            e.preventDefault();
            const formData = new FormData(this);
            const data = Object.fromEntries(formData.entries());
            data.es_cortesia = true;

            fetch('/rrpp/generar_pase', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            })
                .then(function (r) {
                    return r.json();
                })
                .then(function (res) {
                    if (res.success) {
                        window.open(res.link_whatsapp, '_blank');
                        location.reload();
                    } else {
                        alert(res.error || 'Error al emitir pase de cortesía');
                    }
                })
                .catch(function () {
                    alert('Error de conexión al emitir la cortesía.');
                });
        });
    }

    const btnCopiarUrlLista = document.getElementById('btnCopiarUrlLista');
    if (btnCopiarUrlLista) {
        btnCopiarUrlLista.addEventListener('click', function () {
            const urlTexto = `${window.location.origin}/lista`;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(urlTexto).then(function () {
                    btnCopiarUrlLista.textContent = '¡Copiado!';
                    setTimeout(function () {
                        btnCopiarUrlLista.textContent = 'Copiar link';
                    }, 1500);
                });
            }
        });
    }

    document.querySelectorAll('input[name="modo_rrpp"]').forEach(function (radio) {
        const form = radio.closest('form');
        if (!form) return;
        const selectorDestino = form.querySelector('.js-modo-seleccion')?.dataset.target;
        const contenedor = selectorDestino ? document.querySelector(selectorDestino) : null;

        radio.addEventListener('change', function () {
            if (!contenedor) return;
            const esSeleccion = Boolean(form.querySelector('.js-modo-seleccion')?.checked);
            contenedor.classList.toggle('d-none', !esSeleccion);
        });
    });
});
