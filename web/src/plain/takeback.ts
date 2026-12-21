export function hold(confirm: () => void) {
  const button = document.createElement("button");
  button.className = "hold";
  button.textContent = "Hold to take it back";
  const hint = document.createElement("p");
  hint.id = "hold-hint";
  hint.textContent = "Press and hold";
  button.setAttribute("aria-describedby", hint.id);

  let active: string | number | undefined;
  let timer: number;
  function cancel() {
    window.clearTimeout(timer);
    active = undefined;
    window.removeEventListener("blur", cancel);
  }
  function start(input: string | number) {
    if (active !== undefined || button.disabled) return;
    active = input;
    window.addEventListener("blur", cancel);
    timer = window.setTimeout(() => {
      cancel();
      confirm();
    }, 600);
  }
  button.onpointerdown = event => {
    if (event.button !== 0 || active !== undefined) return;
    button.setPointerCapture(event.pointerId);
    start(event.pointerId);
  };
  button.onpointerup = button.onpointercancel = button.onlostpointercapture = event => {
    if (active === event.pointerId) cancel();
  };
  button.onkeydown = event => {
    if (event.key !== " " && event.key !== "Enter") return;
    event.preventDefault();
    if (!event.repeat) start(event.key);
  };
  button.onkeyup = event => { if (event.key === active) cancel(); };
  button.onblur = cancel;
  return { button, hint, cancel };
}
