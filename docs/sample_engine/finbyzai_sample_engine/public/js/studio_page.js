// A FinByzAI Studio page. Studio loads this module and calls mount() with an element and a
// context ({ call, route, user }); unmount() runs when the user leaves the page.
export function mount(el, { call }) {
	el.innerHTML = "<h2>Sample Engine</h2><p>Your latest notes and their word counts.</p><ul></ul>";
	const list = el.querySelector("ul");
	call("finbyzai_sample_engine.engine.note_stats").then((notes) => {
		for (const note of notes) {
			const item = document.createElement("li");
			item.textContent = `${note.title}: ${note.words} words`;
			list.appendChild(item);
		}
	});
}

export function unmount(el) {
	el.innerHTML = "";
}
