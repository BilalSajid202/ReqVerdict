import * as vscode from 'vscode';
import { Commands } from './commands';
import { Controller } from './controller';
import { Core } from './core';
import { Navigation } from './navigation';
import { Problems } from './problems';
import { Views } from './views';

let controller: Controller | undefined;

export async function activate(context: vscode.ExtensionContext): Promise<unknown> {
  const c = controller = new Controller(context);
  const navigation = new Navigation(c);
  const views = new Views(c);
  const problems = new Problems(c);
  const commands = new Commands(c, navigation, context.extensionUri, context.secrets);
  context.subscriptions.push(c, navigation, views, problems, commands);
  const opened = c.open();
  // The tests need the parts. Other extensions get nothing.
  if (context.extensionMode === vscode.ExtensionMode.Test) { return { controller: c, views, navigation, problems, commands, Core, opened, context }; }
  return undefined;
}

export async function deactivate(): Promise<void> {
  await controller?.core.stop();
}
