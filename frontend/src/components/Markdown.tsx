import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export function Markdown({ text }: { text: string }) {
  return (
    <div className="prose">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        // Model-written text: an image URL would make the reader's browser call another server.
        disallowedElements={["img"]}
        components={{
          a: ({ node: _node, ...props }) => <a {...props} target="_blank" rel="noreferrer" />,
          table: ({ node: _node, ...props }) => <div className="table-wrap" tabIndex={0}><table className="data-table" {...props} /></div>,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
