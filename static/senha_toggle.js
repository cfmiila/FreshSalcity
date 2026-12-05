// Mostrar/ocultar senha: liga cada botão .senha-toggle ao campo indicado em aria-controls.
// Funciona com quantos campos de senha houver na página (login, alterar senha...).
(function () {
  document.querySelectorAll('.senha-toggle').forEach(function (botao) {
    var campo = document.getElementById(botao.getAttribute('aria-controls'));
    if (!campo) return;
    var olho = botao.querySelector('.icone-olho');
    var olhoFechado = botao.querySelector('.icone-olho-fechado');

    botao.addEventListener('click', function () {
      var mostrar = campo.type === 'password';
      campo.type = mostrar ? 'text' : 'password';
      // toggleAttribute: a propriedade .hidden não existe em <svg>
      olho.toggleAttribute('hidden', mostrar);
      olhoFechado.toggleAttribute('hidden', !mostrar);
      var rotulo = mostrar ? 'Ocultar senha' : 'Mostrar senha';
      botao.setAttribute('aria-label', rotulo);
      botao.setAttribute('aria-pressed', String(mostrar));
      botao.title = rotulo;
      campo.focus();
    });
  });
})();
