import { describe, expect, it } from 'vitest';
import type { Schema } from '../src/api';
import { snapshotCsvTemplate, snapshotFromCsv } from '../src/snapshot-csv';

const base:Schema['SnapshotPayload']={
  schema:'zavoz.snapshot.v1',
  problem:{
    version:'early',days:2,as_of:3,provenance:'SYNTHETIC',
    sites:[{id:'north',stock:10,capacity:70,demand:[3,4]},{id:'other',stock:20,capacity:40,demand:[2,2]}],
    scenarios:[{id:'wet',demand:{north:[2,6],other:[1,2]}},{id:'dry'}],
    legs:[{id:'river'}],
  },
};

describe('snapshot CSV',()=>{
  it('applies stock and explicit daily demand while preserving other recipients and transport',()=>{
    const result=snapshotFromCsv('\uFEFFsite_id;stock_t;demand_t_per_day\r\n"north";19;0\r\n\r\n',base);
    expect(result).toMatchObject({rows:1,updatedDemand:1,payload:{problem:{
      version:'early:csv',previous_version:'early',as_of:3,legs:[{id:'river'}],
      sites:[{id:'north',stock:19,demand:[0,0]},{id:'other',stock:20,demand:[2,2]}],
      scenarios:[{id:'wet',demand:{other:[1,2]}},{id:'dry'}],
    }}});
    expect(base.problem.sites).toMatchObject([{stock:10},{stock:20}]);
  });

  it('round-trips the UTF-8 template and preserves demand when blank',()=>{
    const template=snapshotCsvTemplate(base);
    expect(template).toContain('site_id;stock_t;demand_t_per_day');
    const result=snapshotFromCsv(template,base);
    expect(result.rows).toBe(2);
    expect(result.payload.problem.sites).toEqual(base.problem.sites);
    expect(result.payload.problem.scenarios).toEqual(base.problem.scenarios);
    expect(snapshotFromCsv('stock_t,site_id\n8,other',base).rows).toBe(1);
  });

  it.each([
    ['site_id,stock_t\nnorth,1\nnorth,2','повторяется'],
    ['site_id,stock_t\nmissing,12','неизвестный site_id'],
    ['site_id,stock_t\nnorth,71','выше вместимости'],
    ['site_id,stock_t\nnorth,1.2','целым числом'],
    ['site_id,stock_t\n"north,4','незакрытая кавычка'],
    ['site_id,stock_t,cost\nnorth,1,2','Столбцы CSV'],
  ])('reports invalid file data', (csv,reason)=>{
    expect(()=>snapshotFromCsv(csv,base)).toThrow(reason);
  });

  it('does not export a spreadsheet formula from an unsafe identifier',()=>{
    const unsafe={...base,problem:{...base.problem,sites:[{id:'=1+1',stock:10}]}};
    expect(()=>snapshotCsvTemplate(unsafe)).toThrow('некорректный идентификатор');
  });

  it('does not convert a server-prepared critical scenario into an editable snapshot',()=>{
    const critical={...base,problem:{...base.problem,operational_policy:'criticality_v1'}};
    expect(()=>snapshotFromCsv('site_id,stock_t\nnorth,12',critical)).toThrow('обычный сценарий');
  });
});
