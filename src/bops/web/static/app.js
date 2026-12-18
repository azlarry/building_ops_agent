// Streams an agent run into its chat turn. The server sends one HTML fragment
// per SSE event: "step" fragments go into the step list, "answer" replaces the
// answer slot, "done" ends the stream. Native EventSource resumes after a
// dropped connection with Last-Event-ID, so steps are never duplicated.
(function () {
  function connect(turn) {
    if (turn.dataset.connected) return;
    turn.dataset.connected = "1";
    const steps = turn.querySelector(".step-list");
    const slot = turn.querySelector(".answer-slot");
    const source = new EventSource(turn.dataset.stream);
    source.addEventListener("step", (e) => {
      steps.insertAdjacentHTML("beforeend", e.data);
    });
    source.addEventListener("answer", (e) => {
      slot.innerHTML = e.data;
    });
    source.addEventListener("done", () => {
      source.close();
      turn.classList.add("finished");
    });
  }
  document.addEventListener("htmx:load", (e) => {
    const root = e.detail.elt;
    if (root.matches && root.matches("[data-stream]")) connect(root);
    root.querySelectorAll && root.querySelectorAll("[data-stream]").forEach(connect);
  });
})();
