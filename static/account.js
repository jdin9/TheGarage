// Shows who's signed in (through The Mudroom) in the menu, with Sign out.
(async () => {
  const list = document.querySelector(".menu-list");
  if (!list) return;
  try {
    const res = await fetch("/auth/me", { credentials: "same-origin" });
    const { user } = await res.json();
    if (!user) return;
    const who = document.createElement("p");
    who.className = "menu-who";
    who.textContent = `Signed in as @${user.username}`;
    const form = document.createElement("form");
    form.method = "post";
    form.action = "/auth/sign-out";
    const button = document.createElement("button");
    button.type = "submit";
    button.className = "menu-signout";
    button.textContent = "Sign out";
    form.append(button);
    list.append(who, form);
  } catch {
    // Running without sign-in (on your own computer): nothing to show.
  }
})();
