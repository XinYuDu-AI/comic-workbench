#import <Cocoa/Cocoa.h>

static BOOL ComicFail(NSError **error, NSString *message) {
    if (error) *error=[NSError errorWithDomain:@"ComicWorkbench" code:1 userInfo:@{NSLocalizedDescriptionKey:message}];
    return NO;
}
static NSString *ComicDataRoot(NSDictionary *environment, NSError **error) {
    NSString *path=environment[@"COMIC_DATA_ROOT"];
    if (!path.length) path=[NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/ComicWorkbench"];
    if (!path.isAbsolutePath) {ComicFail(error,[NSString stringWithFormat:@"工作台数据目录必须是绝对路径：%@",path]);return nil;}
    path=[path stringByStandardizingPath];
    // realpath preserves the physical /private path used by the shell and Python.
    NSString *parent=path;NSMutableArray *missing=[NSMutableArray new];char *physical=NULL;
    while (!(physical=realpath(parent.fileSystemRepresentation,NULL))) {
        NSString *next=[parent stringByDeletingLastPathComponent];
        if ([next isEqualToString:parent]) break;
        [missing insertObject:parent.lastPathComponent atIndex:0];parent=next;
    }
    if (physical) {
        path=[[NSFileManager defaultManager] stringWithFileSystemRepresentation:physical length:strlen(physical)];free(physical);
        for (NSString *component in missing) path=[path stringByAppendingPathComponent:component];
    }
    if ([[NSFileManager defaultManager] fileExistsAtPath:[path stringByAppendingPathComponent:@"workbench.json"]]) {
        ComicFail(error,[NSString stringWithFormat:@"请使用新的独立工作台目录。旧作品目录不会被转换：%@",path]);return nil;
    }
    return path;
}
static NSString *ComicPrepareLog(NSString *data, NSError **error) {
    NSFileManager *manager=[NSFileManager defaultManager];NSError *cause=nil;
    if (![manager createDirectoryAtPath:data withIntermediateDirectories:YES attributes:@{NSFilePosixPermissions:@0700} error:&cause]) {
        ComicFail(error,[NSString stringWithFormat:@"无法创建工作台数据目录 %@：%@",data,cause.localizedDescription]);return nil;
    }
    NSString *log=[data stringByAppendingPathComponent:@".workbench.log"];
    if (![manager fileExistsAtPath:log] && ![manager createFileAtPath:log contents:nil attributes:@{NSFilePosixPermissions:@0600}]) {
        ComicFail(error,[NSString stringWithFormat:@"无法创建工作台日志：%@",log]);return nil;
    }
    return log;
}

@interface ComicLauncher : NSObject <NSApplicationDelegate>
@property(strong) NSTask *task;
@end
@implementation ComicLauncher
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    [self launchWorkbench];
}
- (void)fail:(NSString *)message {
    NSAlert *alert=[NSAlert new];alert.messageText=@"漫画工作台暂时未能启动";alert.informativeText=message;
    [alert runModal];[NSApp terminate:nil];
}
- (void)launchWorkbench {
    NSError *error=nil;
    NSMutableDictionary *environment=[[[NSProcessInfo processInfo] environment] mutableCopy];
    NSString *data=ComicDataRoot(environment,&error);
    if (!data) {[self fail:error.localizedDescription];return;}
    NSString *log=ComicPrepareLog(data,&error);
    if (!log) {[self fail:error.localizedDescription];return;}
    NSFileHandle *handle=[NSFileHandle fileHandleForWritingAtPath:log];
    if (!handle) {[self fail:[NSString stringWithFormat:@"无法打开工作台日志：%@",log]];return;}
    [handle seekToEndOfFile];environment[@"COMIC_DATA_ROOT"]=data;
    NSTask *task=[NSTask new];task.executableURL=[NSURL fileURLWithPath:@"/bin/zsh"];
    task.arguments=@[[[[NSBundle mainBundle] resourcePath] stringByAppendingPathComponent:@"runtime/assets/launch.command"]];
    task.environment=environment;
    task.standardOutput=handle;task.standardError=handle;task.standardInput=[NSFileHandle fileHandleWithNullDevice];
    __weak ComicLauncher *weakSelf=self;
    task.terminationHandler=^(NSTask *ended){dispatch_async(dispatch_get_main_queue(), ^{
        if (ended.terminationStatus!=0) {
            NSAlert *alert=[NSAlert new];alert.messageText=@"漫画工作台暂时未能启动";
            alert.informativeText=[NSString stringWithFormat:@"启动错误已保存在 %@。请检查本机 Python、Pillow 与 Codex 环境。",log];
            [alert runModal];
        }
        if (weakSelf.task==ended) [NSApp terminate:nil];
    });};
    if (![task launchAndReturnError:&error]) {NSAlert *alert=[NSAlert new];alert.messageText=@"无法启动漫画工作台";alert.informativeText=error.localizedDescription;[alert runModal];[NSApp terminate:nil];return;}
    if (!self.task || !self.task.running) self.task=task;
}
- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)flag {[self launchWorkbench];return YES;}
@end
int main(int argc,const char *argv[]) {
    @autoreleasepool {
        if (argc>1 && strcmp(argv[1],"--diagnose")==0) {
            NSError *error=nil;NSString *data=ComicDataRoot([[NSProcessInfo processInfo] environment],&error);
            NSString *entry=[[[NSBundle mainBundle] resourcePath] stringByAppendingPathComponent:@"runtime/assets/launch.command"];
            NSDictionary *report=@{@"nativeLauncher":@YES,@"entryExists":@([[NSFileManager defaultManager] isExecutableFileAtPath:entry]),@"bundlePath":[[NSBundle mainBundle] bundlePath],@"dataRoot":data?:@"",@"error":error.localizedDescription?:@""};
            NSData *json=[NSJSONSerialization dataWithJSONObject:report options:0 error:nil];
            [[NSFileHandle fileHandleWithStandardOutput] writeData:json];
            return data?0:1;
        }
        NSApplication *app=[NSApplication sharedApplication];
        ComicLauncher *delegate=[ComicLauncher new];
        app.delegate=delegate;[app setActivationPolicy:NSApplicationActivationPolicyAccessory];[app run];
    }
    return 0;
}
