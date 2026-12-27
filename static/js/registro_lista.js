(function () {
    const formTitular = document.getElementById('formTitularLista');
    const inputNombre = document.getElementById('titularNombre');
    const inputDni = document.getElementById('titularDni');
    const inputWhatsapp = document.getElementById('titularWhatsapp');
    const contenedorAmigos = document.getElementById('contenedorInputsAmigos');
    const btnAgregarAmigo = document.getElementById('btnAgregarAmigo');
    const btnGenerarListaFinal = document.getElementById('btnGenerarListaFinal');
    const alertaModal = document.getElementById('alertaModalLista');
    const modalEl = document.getElementById('modalListaAmigos');
    const modalInstance = modalEl && window.bootstrap ? new window.bootstrap.Modal(modalEl) : null;

    let contadorAmigos = 0;

    if (inputNombre) {
        inputNombre.addEventListener('input', function () {
            this.value = this.value.toUpperCase();
        });
    }

    function crearInputAmigo(numero) {
        const div = document.createElement('div');
        div.className = 'input-group input-group-sm';

        const span = document.createElement('span');
        span.className = 'input-group-text bg-dark text-gold border-secondary fw-bold';
        span.textContent = String(numero);

        const inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'form-control bg-dark text-white border-secondary amigo-nombre-input';
        inp.style.textTransform = 'uppercase';
        inp.placeholder = `Nombre y apellido del amigo ${numero}`;

        inp.addEventListener('input', function () {
            this.value = this.value.toUpperCase();
        });

        div.appendChild(span);
        div.appendChild(inp);
        return div;
    }

    function inicializarCincoInputs() {
        if (!contenedorAmigos) return;
        contenedorAmigos.innerHTML = '';
        contadorAmigos = 0;
        for (let i = 1; i <= 5; i++) {
            contadorAmigos++;
            contenedorAmigos.appendChild(crearInputAmigo(contadorAmigos));
        }
    }

    if (btnAgregarAmigo) {
        btnAgregarAmigo.addEventListener('click', function () {
            if (!contenedorAmigos) return;
            contadorAmigos++;
            contenedorAmigos.appendChild(crearInputAmigo(contadorAmigos));
            const inputs = contenedorAmigos.querySelectorAll('.amigo-nombre-input');
            if (inputs.length > 0) {
                inputs[inputs.length - 1].focus();
            }
        });
    }

    if (formTitular) {
        formTitular.addEventListener('submit', function (e) {
            e.preventDefault();
            if (!inputNombre || !inputDni || !inputWhatsapp) return;

            inputNombre.value = (inputNombre.value || '').trim().toUpperCase();
            if (!inputNombre.value || !inputDni.value.trim() || !inputWhatsapp.value.trim()) {
                return;
            }
            if (alertaModal) {
                alertaModal.classList.add('d-none');
                alertaModal.textContent = '';
            }
            if (contenedorAmigos && contenedorAmigos.children.length === 0) {
                inicializarCincoInputs();
            }
            if (modalInstance) {
                modalInstance.show();
            }
        });
    }

    if (btnGenerarListaFinal) {
        btnGenerarListaFinal.addEventListener('click', async function () {
            const amigos = Array.from(document.querySelectorAll('.amigo-nombre-input'))
                .map((el) => (el.value || '').trim().toUpperCase())
                .filter((val) => val.length > 0);

            if (amigos.length === 0) {
                if (alertaModal) {
                    alertaModal.textContent = 'Ingresá al menos un amigo antes de generar la lista.';
                    alertaModal.classList.remove('d-none');
                }
                return;
            }

            if (alertaModal) {
                alertaModal.classList.add('d-none');
            }
            btnGenerarListaFinal.disabled = true;
            btnGenerarListaFinal.textContent = 'Generando...';

            try {
                const res = await fetch('/api/lista/generar', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        titular_nombre: ((inputNombre && inputNombre.value) || '').trim().toUpperCase(),
                        titular_dni: ((inputDni && inputDni.value) || '').trim(),
                        titular_whatsapp: ((inputWhatsapp && inputWhatsapp.value) || '').trim(),
                        amigos: amigos
                    })
                });
                const data = await res.json();

                if (res.ok && data.ok && data.url_qr) {
                    window.location.href = data.url_qr;
                } else {
                    if (alertaModal) {
                        alertaModal.textContent = data.error || 'No se pudo generar la lista.';
                        alertaModal.classList.remove('d-none');
                    }
                    btnGenerarListaFinal.disabled = false;
                    btnGenerarListaFinal.textContent = 'Generar Lista';
                }
            } catch (_) {
                if (alertaModal) {
                    alertaModal.textContent = 'Error de conexión al generar el QR.';
                    alertaModal.classList.remove('d-none');
                }
                btnGenerarListaFinal.disabled = false;
                btnGenerarListaFinal.textContent = 'Generar Lista';
            }
        });
    }

    inicializarCincoInputs();
})();