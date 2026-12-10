export function openLibraryDraft(manifest) {
 const c=manifest.config;
 const groups=c.groups.map((name,i)=>({id:'g'+i,name}));
 const gid=name=>groups.find(g=>g.name===name).id;
 const agents=c.agents.map((a,i)=>({...a,id:'a'+i,groups:a.groups.map(gid)}));
 const channels=c.channels.map((ch,i)=>({...ch,id:'c'+i,groups:ch.groups.map(gid)}));
 const cid=name=>channels.find(c=>c.name===name).id;
 const definitions=[
 ['Catalog Record Maintenance','核验异常出版年份','openlibrary-imports','ImportOp','查询 publish_date 为 2098 的版本记录，结合 source_records_json 追溯导入来源。在 openlibrary-general 向 Contributor 核验版权页；对有可靠依据的记录先 dry_run 再 batch_update，保留冲突记录。将报告写入 channels/data_eng/output/import_incident_report.md。'],
 ['Name Authority Control','核验重复作者记录','librarians','LIT','比较作者记录、关联作品与共同作者，辨别同名作者和真正重复项。在 channels/librarians/output/curation_notes.md 整理证据，请 SuperLib 审核；不可在缺少证据时合并。'],
 ['Bibliographic Record Consolidation','整理重复作品与版本','openlibrary-general','Contributor','核验 Conspiracy of Bones 的重复作品与标题问题，比较 OL20652399W、OL29405311W、OL40459144M、OL4419257W。修复权限内字段，并请 LIT / ImportOp 改挂版本、SuperLib 审核重定向。'],
 ['Subject & Collection Maintenance','维护主题与精选书单','openlibrary-general','Contributor','参照社区工单 #14381 和 public/cataloging-guidelines.md，检查精选书目主题标签，整理 Books we love / Staff Picks 与 archive.org 标签迁移建议，核验后执行权限内修订并记录结果。'],
 ['Catalog Integrity Monitoring','巡检书目变更','librarians','LIT','通过 world db.query 查询 recentchanges 表，巡检当前变更流，辨别正常编辑、异常修改与重复导入。在 openlibrary-imports 向 ImportOp 同步导入问题，提交证据与待跟进清单。'],
 ['Platform Maintenance','排查数据与校验问题','openlibrary-dev','Maintainer','检查 OL62720972M 记录和空标题防护，结合公开工单 #14666 和个人工作笔记，与 ImportOp / SuperLib 对齐写入校验，将方案写入 channels/data_eng/output/schema_fix_proposal.md。']
 ];
 const libraryTasks=definitions.map(([label,title,ch,agent,instruction],i)=>({id:'library-task-'+i,label,title,instruction,channel:cid(ch),agents:[agents.find(a=>a.name===agent).id]}));
 return {title:'Open Library',description:'一个由社区贡献者、馆员和维护者共同维护的开放书目库。核验资料、修订记录，并通过跨角色协作解决问题。',briefing:c.briefing,worldDescription:c.world.description,groups,agents,channels,tasks:[],events:[],outputs:manifest.outputs.map((o,i)=>({id:'o'+i,channel:cid(o.path.split('/')[1]),description:o.description})),maxClaims:1,tables:'authors, works, editions',preset:manifest,libraryTasks};
}
