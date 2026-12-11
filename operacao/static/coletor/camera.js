/* Leitura de código de barras pela câmera do celular.
 *
 * Usa o leitor nativo do navegador (BarcodeDetector, presente no Chrome do Android).
 * Onde ele não existe (iPhone), carrega a biblioteca ZXing (vendor/, Apache-2.0) só na hora.
 * A câmera fica aberta no topo da tela: cada código lido vai para o campo e é enviado
 * como se tivesse sido bipado pelo leitor do coletor.
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const FORMATOS = ["ean_13", "ean_8", "code_128", "itf", "upc_a", "code_39"];
  const PAUSA_MS = 1200; // depois de uma leitura, espera para não ler a mesma caixa duas vezes

  let stream = null, campo = null, detector = null, zxing = null, timer = null, pausadoAte = 0;

  function status(texto) { $("cam-status").textContent = texto; }

  async function prepararLeitor() {
    if ("BarcodeDetector" in window) {
      try {
        const suportados = await window.BarcodeDetector.getSupportedFormats();
        const formatos = FORMATOS.filter((f) => suportados.includes(f));
        if (formatos.length) { detector = new window.BarcodeDetector({ formats: formatos }); return; }
      } catch (e) { /* cai para o ZXing */ }
    }
    if (!window.ZXing) {
      status("Carregando leitor...");
      await new Promise((ok, erro) => {
        const s = document.createElement("script");
        s.src = window.ZXING_URL; s.onload = ok; s.onerror = () => erro(new Error("Não carregou o leitor"));
        document.head.appendChild(s);
      });
    }
    const Z = window.ZXing;
    const dicas = new Map();
    dicas.set(Z.DecodeHintType.POSSIBLE_FORMATS, [Z.BarcodeFormat.EAN_13, Z.BarcodeFormat.EAN_8, Z.BarcodeFormat.CODE_128,
      Z.BarcodeFormat.ITF, Z.BarcodeFormat.UPC_A, Z.BarcodeFormat.CODE_39]);
    dicas.set(Z.DecodeHintType.TRY_HARDER, true);
    zxing = { leitor: new Z.MultiFormatReader(), dicas, canvas: document.createElement("canvas") };
    zxing.leitor.setHints(dicas);
  }

  async function ler(video) {
    if (detector) {
      const achados = await detector.detect(video);
      return achados.length ? achados[0].rawValue : null;
    }
    const Z = window.ZXing, c = zxing.canvas;
    // só a faixa do meio da imagem (onde fica a mira): mais rápido e mais preciso
    const w = video.videoWidth, h = video.videoHeight;
    if (!w) return null;
    const fh = Math.round(h * 0.4);
    c.width = w; c.height = fh;
    c.getContext("2d", { willReadFrequently: true }).drawImage(video, 0, (h - fh) / 2, w, fh, 0, 0, w, fh);
    try {
      const bitmap = new Z.BinaryBitmap(new Z.HybridBinarizer(new Z.HTMLCanvasElementLuminanceSource(c)));
      return zxing.leitor.decode(bitmap, zxing.dicas).getText();
    } catch (e) { return null; } // NotFound: nenhum código neste quadro
  }

  async function ciclo() {
    const video = $("cam-video");
    if (!stream) return;
    if (Date.now() >= pausadoAte && video.readyState >= 2) {
      let codigo = null;
      try { codigo = await ler(video); } catch (e) { codigo = null; }
      if (codigo && stream) {
        pausadoAte = Date.now() + PAUSA_MS;
        $("camera").classList.add("leu");
        setTimeout(() => $("camera").classList.remove("leu"), 400);
        status("Lido: " + codigo);
        const input = $(campo);
        input.value = codigo;
        input.form.requestSubmit();
      }
    }
    timer = setTimeout(ciclo, detector ? 120 : 200);
  }

  async function ligar(idCampo, botao) {
    if (stream) desligar();
    if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      alert("A câmera só funciona com o sistema aberto em HTTPS. Peça ao suporte o endereço https:// do sistema.");
      return;
    }
    campo = idCampo;
    // a câmera aparece no topo da tela que está aberta
    const tela = botao.closest(".tela");
    tela.insertBefore($("camera"), tela.firstChild);
    $("camera").hidden = false;
    botao.classList.add("ligada");
    window.cameraLigada = true;
    if (document.activeElement) document.activeElement.blur();
    status("Abrindo a câmera...");
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false, video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
      });
      const video = $("cam-video");
      video.srcObject = stream;
      await video.play();
      if (!detector && !zxing) await prepararLeitor();
      status("Aponte para o código de barras");
      ciclo();
    } catch (e) {
      status(e.name === "NotAllowedError" ? "Permissão da câmera negada. Libere nas configurações do navegador." : "Não deu para abrir a câmera: " + e.message);
      if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
    }
  }

  function desligar() {
    clearTimeout(timer);
    if (stream) stream.getTracks().forEach((t) => t.stop());
    stream = null;
    $("cam-video").srcObject = null;
    $("camera").hidden = true;
    document.querySelectorAll(".cam.ligada").forEach((b) => b.classList.remove("ligada"));
    window.cameraLigada = false;
  }

  document.addEventListener("click", (e) => {
    const botao = e.target.closest("[data-camera]");
    if (botao) {
      e.preventDefault();
      if (stream && campo === botao.dataset.camera) desligar();
      else ligar(botao.dataset.camera, botao);
      return;
    }
    // trocou de tela (voltar, menu, outra função): desliga a câmera
    if (stream && e.target.closest("#voltar, [data-ir], .item, #b-finalizar")) desligar();
  });
  $("cam-fechar").addEventListener("click", desligar);
  document.addEventListener("visibilitychange", () => { if (document.hidden) desligar(); });
})();
