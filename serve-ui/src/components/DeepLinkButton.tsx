import { useToast } from "./Toast";

export function DeepLinkButton({ href, label = "Copy link" }: { href: string; label?: string }) {
  const { addToast } = useToast();
  return (
    <button
      type="button"
      className="btn btn-ghost btn-sm"
      onClick={() => {
        navigator.clipboard.writeText(href).then(() => addToast("Link copied", "success"));
      }}
    >
      {label}
    </button>
  );
}
