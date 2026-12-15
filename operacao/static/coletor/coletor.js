/* App do coletor. Leitor em modo teclado: o código chega no campo com Enter no fim. */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const FILA = "coletor-fila";
  const estado = { modo: null, alvo: null, vols: [], staging: null, stagingCont: 0, tela: "menu" };

  // ------------------------------------------------------------ som e vibração
  let audio;
  function bip(cor) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      const tons = { verde: [[1200, 0.12]], amarelo: [[800, 0.1], [800, 0.1]], vermelho: [[220, 0.6]], cinza: [[600, 0.15]] }[cor] || [];
      let t = audio.currentTime;
      tons.forEach(([freq, dur]) => {
        const o = audio.createOscillator(), g = audio.createGain();
        o.frequency.value = freq; o.type = cor === "vermelho" ? "square" : "sine";
        g.gain.value = 0.3; o.connect(g); g.connect(audio.destination);
        o.start(t); o.stop(t + dur); t += dur + 0.08;
      });
    } catch (e) { /* sem áudio */ }
    if (navigator.vibrate) navigator.vibrate(cor === "vermelho" ? [300, 100, 300] : cor === "amarelo" ? [80, 60, 80] : 60);
  }

  function mostrar(el, r) {
    el.className = "feedback " + (r.cor || "neutro");
    const [t, a, b] = el.children;
    t.textContent = r.titulo || ""; a.textContent = r.linha1 || ""; b.textContent = r.linha2 || "";
    if (r.cor) bip(r.cor);
  }

  // ------------------------------------------------------------ rede e fila offline
  function fila() { try { return JSON.parse(localStorage.getItem(FILA) || "[]"); } catch (e) { return []; } }
  function salvarFila(f) { localStorage.setItem(FILA, JSON.stringify(f)); atualizarRede(); }

  function atualizarRede() {
    const n = fila().length;
    $("rede").textContent = navigator.onLine ? (n ? `online · ${n} na fila` : "online") : `sem rede${n ? " · " + n : ""}`;
    $("rede").classList.toggle("off", !navigator.onLine);
    $("fila").textContent = n ? `${n} leitura(s) aguardando envio` : "";
  }

  async function chamar(metodo, url, corpo, opcoes = {}) {
    const init = { method: metodo, credentials: "same-origin", headers: { "X-CSRFToken": window.CSRF } };
    if (corpo instanceof FormData) init.body = corpo;
    else if (corpo) { init.body = JSON.stringify(corpo); init.headers["Content-Type"] = "application/json"; }
    let resp;
    try {
      resp = await fetch(url, init);
    } catch (e) {
      if (opcoes.fila) { const f = fila(); f.push({ url, corpo }); salvarFila(f); }
      return { offline: true };
    }
    if (resp.status === 401) { location.href = "/entrar/?next=/coletor/"; return { erro: "Sessão expirada" }; }
    let dados = {};
    try { dados = await resp.json(); } catch (e) { dados = { erro: "Resposta inválida do servidor (" + resp.status + ")" }; }
    if (!resp.ok) return { erro: dados.erro || "Erro " + resp.status };
    return { dados };
  }

  let enviando = false;
  async function enviarFila() {
    if (enviando) return;
    enviando = true;
    try {
      let f = fila();
      while (f.length) {
        const item = f[0];
        const r = await chamar("POST", item.url, item.corpo);
        if (r.offline) break;
        f = fila(); f.shift(); salvarFila(f); // erro de regra também sai da fila (fica registrado no servidor)
      }
    } finally { enviando = false; atualizarRede(); }
  }
  window.addEventListener("online", () => { atualizarRede(); enviarFila(); });
  window.addEventListener("offline", atualizarRede);
  setInterval(enviarFila, 15000);

  // ------------------------------------------------------------ navegação
  const titulos = { menu: "Coletor", lista: "", bipar: "", staging: "Armazenar", fim: "Resumo" };
  function ir(tela) {
    estado.tela = tela;
    ["menu", "lista", "bipar", "staging", "fim"].forEach((t) => ($("tela-" + t).hidden = t !== tela));
    $("voltar").hidden = tela === "menu";
    $("titulo").textContent = titulos[tela] || (estado.modo === "carregamento" ? "Carregamento" : "Recebimento");
    focar();
  }
  function focar() {
    const campo = { menu: "consulta", bipar: "codigo", staging: "s-codigo" }[estado.tela];
    // com a câmera ligada não foca o campo, senão o teclado do celular cobre a tela
    if (campo && !window.cameraLigada && !document.querySelector("dialog[open]")) setTimeout(() => $(campo).focus(), 50);
  }
  document.addEventListener("click", (e) => {
    const destino = e.target.closest("[data-ir]");
    if (!destino) return;
    const t = destino.dataset.ir;
    if (t === "recebimento" || t === "carregamento") abrirLista(t);
    else if (t === "staging") abrirStaging();
    else ir(t);
  });
  $("voltar").addEventListener("click", () => {
    if (estado.tela === "bipar") abrirLista(estado.modo);
    else ir("menu");
  });
  // o leitor digita no campo em foco: se o operador tocou fora, devolve o foco
  document.addEventListener("focusout", () => setTimeout(() => {
    if (!document.activeElement || document.activeElement === document.body) focar();
  }, 300));

  // ------------------------------------------------------------ listas
  async function abrirLista(modo) {
    estado.modo = modo;
    ir("lista");
    $("titulo").textContent = modo === "carregamento" ? "Carregamento" : "Recebimento";
    $("lista-dica").textContent = modo === "carregamento" ? "Escolha a carga liberada" : "Escolha a ordem de recebimento";
    $("lista").innerHTML = "<p class='dica'>Carregando...</p>";
    const r = await chamar("GET", modo === "carregamento" ? "/api/cargas/" : "/api/ordens/");
    $("lista").innerHTML = "";
    if (r.offline || r.erro) { $("lista").innerHTML = `<p class='cartao'>${r.erro || "Sem rede. Tente de novo."}</p>`; return; }
    const itens = modo === "carregamento" ? r.dados.cargas : r.dados.ordens;
    if (!itens.length) $("lista").innerHTML = `<p class='cartao'>Nenhuma ${modo === "carregamento" ? "carga liberada" : "ordem aguardando"} agora.</p>`;
    itens.forEach((it) => {
      const b = document.createElement("button");
      b.className = "item";
      const linha2 = modo === "carregamento" ? `${it.rota} · ${it.placa} · staging ${it.staging}` : it.cliente;
      b.innerHTML = `<b></b> · Doca <span></span><small></small><small></small>`;
      b.children[0].textContent = it.codigo; b.children[1].textContent = it.doca;
      b.children[2].textContent = linha2;
      b.children[3].textContent = `${it.lidos} / ${it.esperados} volumes bipados · ${it.status}`;
      b.addEventListener("click", () => abrirAlvo(it.id));
      $("lista").appendChild(b);
    });
  }
  $("atualizar-lista").addEventListener("click", () => abrirLista(estado.modo));

  async function abrirAlvo(id) {
    const base = estado.modo === "carregamento" ? "/api/cargas/" : "/api/ordens/";
    const r = await chamar("GET", base + id + "/");
    if (!r.dados) { alertaLista(r.erro || "Sem rede."); return; }
    estado.alvo = r.dados;
    estado.vols = r.dados.volumes;
    localStorage.setItem("coletor-alvo", JSON.stringify({ modo: estado.modo, alvo: r.dados }));
    $("b-cod").textContent = r.dados.codigo;
    $("b-doca").textContent = "Doca " + r.dados.doca;
    $("b-sub").textContent = estado.modo === "carregamento" ? `${r.dados.rota} · ${r.dados.placa} · pegar no ${r.dados.staging}` : r.dados.cliente;
    $("b-rot").textContent = estado.modo === "carregamento" ? "carregados / total da carga" : "lidos / esperados";
    $("botoes-rec").hidden = estado.modo === "carregamento";
    $("roteiro").hidden = estado.modo !== "carregamento";
    contar(r.dados.lidos, r.dados.esperados);
    mostrar($("feedback"), { titulo: "Pronto para bipar", linha1: "Aperte o gatilho do coletor" });
    ir("bipar");
  }
  function alertaLista(msg) { $("lista").insertAdjacentHTML("afterbegin", `<p class='cartao'></p>`); $("lista").firstChild.textContent = msg; }

  // carregamento: onde pegar as próximas caixas, na ordem dos endereços
  function roteiro() {
    if (estado.modo !== "carregamento") return;
    const grupos = new Map();
    estado.vols.filter((v) => ["REC", "STG"].includes(v.status)).forEach((v) => {
      const chave = (v.local || "") + "|" + (v.desc || "NF " + v.nf);
      const g = grupos.get(chave) || { local: v.local || "sem posição", desc: v.desc || "NF " + v.nf, n: 0 };
      g.n++; grupos.set(chave, g);
    });
    const lista = $("roteiro-lista");
    lista.innerHTML = "";
    const itens = [...grupos.values()];
    itens.slice(0, 4).forEach((g) => {
      const li = document.createElement("li");
      li.innerHTML = "<b></b> · <span></span> · ";
      li.children[0].textContent = g.local; li.children[1].textContent = g.n + " cx";
      li.appendChild(document.createTextNode(g.desc));
      lista.appendChild(li);
    });
    if (itens.length > 4) { const li = document.createElement("li"); li.textContent = `e mais ${itens.length - 4} posição(ões)`; lista.appendChild(li); }
    if (!itens.length) { const li = document.createElement("li"); li.textContent = "Tudo carregado. Toque em Finalizar."; lista.appendChild(li); }
  }

  function contar(lidos, esperados) {
    roteiro();
    if (lidos !== undefined) { $("b-lidos").textContent = lidos; $("b-esp").textContent = esperados; return; }
    const lido = estado.modo === "carregamento" ? ["CAR", "EXP"] : ["REC", "STG", "CAR", "EXP", "PEN"];
    $("b-lidos").textContent = estado.vols.filter((v) => lido.includes(v.status)).length;
    $("b-esp").textContent = estado.vols.length;
  }

  // ------------------------------------------------------------ validação local (para quando não há rede)
  function localizar(codigo, preferidos) {
    let v = estado.vols.find((x) => x.codigo === codigo);
    if (v) return v;
    const daCaixa = estado.vols.filter((x) => x.ean === codigo || x.ean_trib === codigo || x.produto === codigo || (x.outros || []).includes(codigo));
    if (daCaixa.length) return daCaixa.find((x) => preferidos.includes(x.status)) || daCaixa[0];
    const m = codigo.match(/\d{44}/);
    if (!m) return null;
    const daNota = estado.vols.filter((x) => x.chave === m[0]);
    return daNota.find((x) => preferidos.includes(x.status)) || daNota[0] || null;
  }

  function aplicarLocal(codigo) {
    const carreg = estado.modo === "carregamento";
    const livres = carreg ? ["REC", "STG"] : ["ESP"];
    const v = localizar(codigo, livres);
    if (!v) return { cor: "vermelho", titulo: carreg ? "Volume de outra carga" : "Volume não esperado", linha1: codigo, linha2: "Guardado sem rede; confira depois." };
    if (!livres.includes(v.status)) return { cor: "amarelo", titulo: carreg ? "Já carregado" : "Já bipado", linha1: `NF ${v.nf} · cx ${v.seq}/${v.qtd}${v.desc ? " · " + v.desc : ""}`, linha2: "Não conta de novo." };
    v.status = carreg ? "CAR" : "REC";
    return carreg
      ? { cor: "verde", titulo: "Carregado", linha1: `NF ${v.nf} · cx ${v.seq}/${v.qtd}${v.desc ? " · " + v.desc : ""}`, linha2: "(sem rede, será enviado)" }
      : { cor: "verde", titulo: v.rota, linha1: `NF ${v.nf} · cx ${v.seq}/${v.qtd}${v.desc ? " · " + v.desc : ""}`, linha2: `Levar para o staging ${v.staging} (sem rede)` };
  }

  // ------------------------------------------------------------ bipagem
  $("form-bipar").addEventListener("submit", async (e) => {
    e.preventDefault();
    const codigo = $("codigo").value.trim();
    $("codigo").value = "";
    if (!codigo) return;
    const base = estado.modo === "carregamento" ? "/api/cargas/" : "/api/ordens/";
    const local = aplicarLocal(codigo);
    const r = await chamar("POST", `${base}${estado.alvo.id}/bipar/`, { codigo, lido_em: new Date().toISOString() }, { fila: true });
    if (r.offline) { mostrar($("feedback"), local); contar(); }
    else if (r.erro) mostrar($("feedback"), { cor: "vermelho", titulo: "Erro", linha1: r.erro });
    else { mostrar($("feedback"), r.dados); contar(r.dados.lidos, r.dados.esperados); }
    focar();
  });

  $("b-finalizar").addEventListener("click", async () => {
    await enviarFila();
    if (fila().length) { mostrar($("feedback"), { cor: "vermelho", titulo: "Sem rede", linha1: "Há leituras na fila. Finalize quando a rede voltar." }); return; }
    if (estado.modo === "carregamento") return finalizarCarga();
    if (!confirm("Finalizar a conferência desta ordem?")) return focar();
    const r = await chamar("POST", `/api/ordens/${estado.alvo.id}/finalizar/`, {});
    if (!r.dados) { mostrar($("feedback"), { cor: "vermelho", titulo: "Erro", linha1: r.erro || "Sem rede" }); return; }
    telaFim(`${estado.alvo.codigo} · resumo da conferência`, r.dados.lidos, r.dados.faltas, r.dados.sobras,
      (r.dados.descarga ? `Descarga: ${r.dados.descarga}. ` : "") +
      (r.dados.faltas || r.dados.sobras ? `Ordem ficou ${r.dados.status}. O supervisor trata as diferenças no web.` : "Conferência concluída sem diferença."));
  });

  function telaFim(titulo, lidos, faltas, sobras, msg) {
    $("f-titulo").textContent = titulo; $("f-lidos").textContent = lidos;
    $("f-faltas").textContent = faltas; $("f-sobras").textContent = sobras; $("f-msg").textContent = msg;
    localStorage.removeItem("coletor-alvo");
    ir("fim");
  }

  async function finalizarCarga(auth) {
    const r = await chamar("POST", `/api/cargas/${estado.alvo.id}/finalizar/`, auth || {});
    if (!r.dados) { mostrar($("feedback"), { cor: "vermelho", titulo: "Erro", linha1: r.erro || "Sem rede" }); return; }
    if (r.dados.precisa_autorizacao) {
      pedirSupervisor("Saída com falta", `Faltam ${r.dados.faltam} volume(s) das NF ${r.dados.notas.join(", ")}. Essas notas saem da carga e voltam para disponível.`, false,
        (dados) => finalizarCarga(dados));
      return;
    }
    telaFim(`${estado.alvo.codigo} · carregamento finalizado`, r.dados.lidos, r.dados.esperados - r.dados.lidos, 0,
      r.dados.retiradas ? `${r.dados.retiradas} nota(s) retiradas da carga por falta. O supervisor fecha a carga com o lacre no web.` : "Todos os volumes carregados. O supervisor fecha a carga com o lacre no web.");
  }

  // ------------------------------------------------------------ supervisor (desfazer, saída com falta)
  let aoAutorizar = null;
  function pedirSupervisor(titulo, texto, comVolume, callback) {
    $("sup-titulo").textContent = titulo; $("sup-texto").textContent = texto;
    $("sup-codigo").parentElement.hidden = !comVolume;
    ["sup-codigo", "sup-login", "sup-senha", "sup-motivo"].forEach((i) => ($(i).value = ""));
    aoAutorizar = callback;
    $("dlg-sup").showModal();
    $(comVolume ? "sup-codigo" : "sup-login").focus();
  }
  $("dlg-sup").addEventListener("close", () => {
    if ($("dlg-sup").returnValue === "ok" && aoAutorizar) {
      aoAutorizar({ codigo: $("sup-codigo").value.trim(), login: $("sup-login").value.trim(), senha: $("sup-senha").value, motivo: $("sup-motivo").value.trim() });
    }
    aoAutorizar = null; focar();
  });
  $("b-desfazer").addEventListener("click", () => {
    pedirSupervisor("Desfazer bipagem", "Bipe o volume e peça ao supervisor para autorizar.", true, async (d) => {
      d[estado.modo === "carregamento" ? "carga" : "ordem"] = estado.alvo.id;
      const r = await chamar("POST", "/api/desfazer/", d);
      if (!r.dados) return mostrar($("feedback"), { cor: "vermelho", titulo: "Não desfeito", linha1: r.erro || "Sem rede" });
      const v = localizar(d.codigo, estado.modo === "carregamento" ? ["CAR"] : ["REC", "STG"]);
      if (v) v.status = estado.modo === "carregamento" ? "STG" : "ESP";
      mostrar($("feedback"), r.dados); contar();
    });
  });

  // ------------------------------------------------------------ avaria e sem etiqueta
  let modoVol = null;
  function abrirVol(modo) {
    modoVol = modo;
    $("vol-titulo").textContent = modo === "avaria" ? "Avaria" : "Volume sem etiqueta";
    $("vol-texto").textContent = modo === "avaria" ? "Bipe o volume avariado e tire uma foto. Ele vai para o staging PENDENCIAS." : "Bipe a chave da NF-e (DANFE). O sistema recebe o volume e imprime a etiqueta na doca.";
    $("vol-foto-l").hidden = $("vol-obs-l").hidden = modo !== "avaria";
    ["vol-codigo", "vol-obs"].forEach((i) => ($(i).value = ""));
    $("vol-foto").value = "";
    $("dlg-vol").showModal(); $("vol-codigo").focus();
  }
  $("b-avaria").addEventListener("click", () => abrirVol("avaria"));
  $("b-semetq").addEventListener("click", () => abrirVol("semetq"));
  $("dlg-vol").addEventListener("close", async () => {
    if ($("dlg-vol").returnValue !== "ok") return focar();
    const codigo = $("vol-codigo").value.trim();
    let r;
    if (modoVol === "avaria") {
      const fd = new FormData();
      fd.append("codigo", codigo); fd.append("observacao", $("vol-obs").value);
      if ($("vol-foto").files[0]) fd.append("foto", $("vol-foto").files[0]);
      r = await chamar("POST", `/api/ordens/${estado.alvo.id}/avaria/`, fd);
    } else {
      r = await chamar("POST", `/api/ordens/${estado.alvo.id}/sem-etiqueta/`, { codigo, lido_em: new Date().toISOString() });
    }
    if (!r.dados) mostrar($("feedback"), { cor: "vermelho", titulo: "Não registrado", linha1: r.erro || "Precisa de rede para esta função." });
    else {
      const v = localizar(codigo, ["ESP"]);
      if (v && v.status === "ESP") v.status = modoVol === "avaria" ? "PEN" : "REC";
      mostrar($("feedback"), r.dados); contar(r.dados.lidos, r.dados.esperados);
    }
    focar();
  });

  // ------------------------------------------------------------ staging
  function abrirStaging() {
    estado.modo = "staging";
    ir("staging");
    pintarStaging();
  }
  function pintarStaging() {
    $("s-atual").textContent = estado.staging || "nenhum";
    $("s-label").firstElementChild.textContent = estado.staging ? "Caixa (ou outra posição para trocar)" : "Etiqueta da posição";
    $("s-cont").textContent = estado.stagingCont;
  }
  async function validarStaging(codigo, silencioso) {
    const r = await chamar("POST", "/api/staging/validar/", { staging: codigo });
    if (r.dados) {
      estado.staging = r.dados.staging; estado.stagingCont = 0; pintarStaging();
      mostrar($("s-feedback"), { cor: "verde", titulo: `${r.dados.tipo} ${r.dados.staging}`, linha1: `${r.dados.volumes} caixa(s) já estão nela`, linha2: "Agora bipe as caixas" });
      return true;
    }
    if (!silencioso) mostrar($("s-feedback"), { cor: "vermelho", titulo: r.offline ? "Sem rede" : "Posição inválida", linha1: codigo, linha2: r.erro || "Bipe o código do staging de novo quando a rede voltar." });
    return false;
  }
  $("form-staging").addEventListener("submit", async (e) => {
    e.preventDefault();
    const codigo = $("s-codigo").value.trim();
    $("s-codigo").value = "";
    if (!codigo) return;
    if (!estado.staging) { await validarStaging(codigo); return focar(); }
    const r = await chamar("POST", "/api/staging/bipar/", { staging: estado.staging, codigo, lido_em: new Date().toISOString() }, { fila: true });
    if (r.offline) mostrar($("s-feedback"), { cor: "cinza", titulo: "Guardado sem rede", linha1: codigo, linha2: "Será conferido quando a rede voltar." });
    else if (r.erro) mostrar($("s-feedback"), { cor: "vermelho", titulo: "Erro", linha1: r.erro });
    else if (r.dados.titulo === "Volume desconhecido" && await validarStaging(codigo, true)) { /* era outro staging: trocou */ }
    else { if (r.dados.cor === "verde") estado.stagingCont++; mostrar($("s-feedback"), r.dados); pintarStaging(); }
    focar();
  });
  $("s-trocar").addEventListener("click", () => { estado.staging = null; pintarStaging(); mostrar($("s-feedback"), { titulo: "Bipe a posição" }); focar(); });

  // ------------------------------------------------------------ consulta
  $("form-consulta").addEventListener("submit", async (e) => {
    e.preventDefault();
    const codigo = $("consulta").value.trim();
    $("consulta").value = "";
    if (!codigo) return;
    const r = await chamar("GET", "/api/consulta/?codigo=" + encodeURIComponent(codigo));
    const caixa = $("res-consulta");
    caixa.hidden = false;
    if (!r.dados) { caixa.textContent = r.erro || "Sem rede."; bip("vermelho"); return; }
    const d = r.dados;
    caixa.innerHTML = "";
    if (d.local) {
      const t = document.createElement("b"); t.textContent = `${d.local} · ${d.caixas} caixa(s)`; caixa.appendChild(t);
      d.itens.forEach((i) => { const p = document.createElement("div"); p.textContent = `${i.caixas} cx · ${i.desc}`; caixa.appendChild(p); });
      bip("verde"); return;
    }
    [[`NF ${d.nf} · volume ${d.seq}/${d.qtd}`, true], [d.cliente], [`${d.destinatario} · ${d.cidade}`], [`Rota: ${d.rota}`],
     [`Status: ${d.status}`, true], [`Staging atual: ${d.staging} · destino: ${d.destino}`], [d.carga ? `Carga ${d.carga}` : ""], [d.ultima]]
      .forEach(([t, negrito]) => { if (!t) return; const p = document.createElement(negrito ? "b" : "div"); p.textContent = t; caixa.appendChild(p); if (negrito) caixa.appendChild(document.createElement("br")); });
    bip("verde");
  });

  // ------------------------------------------------------------ início
  async function iniciar() {
    atualizarRede();
    ir("menu");
    const r = await chamar("GET", "/api/eu/");
    if (r.dados) $("quem").textContent = r.dados.nome + (r.dados.equipe ? " · " + r.dados.equipe : "");
    enviarFila();
    if ("serviceWorker" in navigator) navigator.serviceWorker.register("/coletor/sw.js").catch(() => {});
  }
  iniciar();
})();
