/** hidur r2: one way to open the Friday-template editor from anywhere (avatar menu «מטלות שישי», the edit button on the Friday list).
 *  AppM3 mounts <TemplateEditorHost/> once; it listens for this event. No payload, no data on the event. */
export const OPEN_TEMPLATE = 'hk:shabbat-template';
export const openTemplateEditor = () => { dispatchEvent(new Event(OPEN_TEMPLATE)); };
