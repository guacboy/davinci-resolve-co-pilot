import { useState, type KeyboardEvent } from "react";

/** A text field with a list below it. The list of the browser itself cannot be styled. */
export function Choice({ id, value, names, onChange }: { id: string; value: string; names: string[]; onChange: (value: string) => void }) {
  const [isOpen, setOpen] = useState(false);
  const [isTyping, setTyping] = useState(false);
  const [marked, setMarked] = useState(-1);
  // Everything is shown until the user types, so another name can be chosen without emptying the field.
  const shown = isTyping ? names.filter((name) => name.toLowerCase().includes(value.toLowerCase())) : names;
  const isShown = isOpen && shown.length > 0;

  const open = () => {
    setOpen(true);
    setTyping(false);
    setMarked(-1);
  };
  const choose = (name: string) => {
    onChange(name);
    setOpen(false);
  };
  const press = (event: KeyboardEvent) => {
    if (event.key === "Escape") setOpen(false);
    if (event.key === "Enter" && isShown && shown[marked]) choose(shown[marked]);
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    if (!isShown) return open();
    const next = marked < 0 && event.key === "ArrowUp" ? shown.length - 1 : marked + (event.key === "ArrowDown" ? 1 : -1);
    setMarked((next + shown.length) % shown.length);
  };

  return (
    <div className="choice">
      <input
        id={id}
        role="combobox"
        aria-expanded={isShown}
        aria-controls={`${id}-names`}
        aria-activedescendant={isShown && shown[marked] ? `${id}-${marked}` : undefined}
        aria-required
        autoComplete="off"
        value={value}
        spellCheck={false}
        onFocus={open}
        onClick={open}
        onBlur={() => setOpen(false)}
        onKeyDown={press}
        onChange={(event) => {
          onChange(event.target.value);
          setOpen(true);
          setTyping(true);
          setMarked(-1);
        }}
      />
      {isShown && (
        // The press must not take the focus from the field, because that closes the list before the click arrives.
        <ul id={`${id}-names`} role="listbox" onMouseDown={(event) => event.preventDefault()}>
          {shown.map((name, place) => (
            <li key={name} id={`${id}-${place}`} role="option" aria-selected={name === value} className={place === marked ? "marked" : ""} onClick={() => choose(name)}>
              {name}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
